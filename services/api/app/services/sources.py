"""周期数据源：扫描、内容指纹、增量比对。

这个模块只做四件事，每件都要能单独解释清楚：

1. **扫描**：把一个目录（或一份远程清单）里的文件列出来，算内容指纹。
2. **比对**：和上次同步记下的指纹比，分出新增、修改、消失。
3. **落盘**：只把有变化的文件复制进一个新的增量批次。
4. **重排**：更新下次检查时间。失败不是终局，一小时后会自己再来一次。

为什么按内容指纹而不是修改时间：共享盘同步工具（网盘客户端、rsync）经常
把 mtime 改掉但内容一个字没动，按时间判断会让每周都"全量重处理"一遍。
反过来，有人原地改了错别字但保留原 mtime 的情况也存在，只有哈希两头都稳。
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Batch, Job, SourceAsset, SourceFeed, SourceFile, SyncRun, utcnow
from app.services.extraction import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    SUPPORTED_TEXT_EXTENSIONS,
    UNSUPPORTED_PROCESSABLE_EXTENSIONS,
    VIDEO_EXTENSIONS,
)
from app.services.jobs import (
    KIND_PROCESS_BATCH,
    KIND_SYNC_SOURCE,
    enqueue,
    find_active_job,
    run_inline,
)

logger = logging.getLogger(__name__)

DEDUPE_SYNC = "sync:{feed_id}"

SOURCE_KINDS = {"folder", "url"}
SOURCE_KIND_LABELS = {
    "folder": "文件夹同步",
    "url": "远程清单",
}

# 数据源里允许出现的扩展名：与界面上能处理的格式保持一致。
SOURCE_EXTENSIONS = (
    SUPPORTED_TEXT_EXTENSIONS
    | IMAGE_EXTENSIONS
    | AUDIO_EXTENSIONS
    | VIDEO_EXTENSIONS
    | UNSUPPORTED_PROCESSABLE_EXTENSIONS
)

# 单次同步最多收多少份文件。超过就截断并如实说明，不做"悄悄只同步一半"。
MAX_FILES_PER_SYNC = 200
# 变化明细里最多保留多少条。记录是为了让人看懂发生了什么，不是当备份用。
MAX_DETAIL_ITEMS = 50
# 同步失败后多久重试。周期是 24 小时的源如果坏了要等一天，太迟钝。
RETRY_DELAY = timedelta(hours=1)


class SourceError(Exception):
    """数据源本身有问题：目录不存在、清单拉不到、格式不对。"""


@dataclass(slots=True)
class ScannedFile:
    relative_path: str
    filename: str
    sha256: str
    size_bytes: int
    # 远程文件的本地缓存副本；目录来源为空，直接从原路径复制。
    local_copy: Path | None = None


@dataclass(slots=True)
class ScanResult:
    files: list[ScannedFile] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class Diff:
    added: list[ScannedFile] = field(default_factory=list)
    modified: list[ScannedFile] = field(default_factory=list)
    unchanged: list[ScannedFile] = field(default_factory=list)
    # (relative_path, 上次的记录)；只用来标记消失，不删知识单元。
    removed: list[tuple[str, SourceFile]] = field(default_factory=list)

    @property
    def changed(self) -> list[ScannedFile]:
        return [*self.added, *self.modified]

    @property
    def has_change(self) -> bool:
        return bool(self.added or self.modified)

    @property
    def empty(self) -> bool:
        return not (self.added or self.modified or self.removed)


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def _skip_reason(path: Path, size: int, max_bytes: int) -> str | None:
    """给"这份文件为什么不进来"一个具体理由，界面上要能逐条看到。"""
    suffix = path.suffix.lower()
    if suffix not in SOURCE_EXTENSIONS:
        return f"不支持的文件类型 {suffix or '（无扩展名）'}"
    if size == 0:
        return "空文件"
    if size > max_bytes:
        return f"超过单文件 {max_bytes // (1024 * 1024)}MB 限制"
    return None


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def _http_client(timeout: float, url: str) -> httpx.Client:
    """拉清单与下载文件用的客户端。

    本机地址强制直连：部署机常常设了 HTTP_PROXY，代理又够不到 127.0.0.1，
    结果是"目录明明能访问却报 502"。这种情况不该要求用户去改环境变量。
    """
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        trust_env=not _is_loopback(url),
    )


def scan_folder(root: Path, *, max_bytes: int, max_files: int = MAX_FILES_PER_SYNC) -> ScanResult:
    """列出一个目录下的文件。目录不存在就明确报错，不要当成"零文件"。"""
    if not root.exists():
        raise SourceError(f"数据源目录不存在：{root}")
    if not root.is_dir():
        raise SourceError(f"数据源路径不是目录：{root}")

    result = ScanResult()
    candidates: list[Path] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        relative = path.relative_to(root)
        # 隐藏目录（.git、.sync、.DS_Store 所在层级）几乎是同步工具的中间状态，
        # 混进知识库只会制造噪声。
        if any(part.startswith(".") for part in relative.parts):
            continue
        if not path.is_file():
            continue
        candidates.append(path)

    for path in candidates:
        if len(result.files) >= max_files:
            result.skipped.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "reason": f"超过单次同步 {max_files} 份上限，未纳入本次同步，请拆分数据源",
                }
            )
            continue
        try:
            size = path.stat().st_size
        except OSError as exc:
            result.skipped.append({"path": path.relative_to(root).as_posix(), "reason": str(exc)})
            continue
        reason = _skip_reason(path, size, max_bytes)
        if reason:
            result.skipped.append({"path": path.relative_to(root).as_posix(), "reason": reason})
            continue
        digest, size = _hash_file(path)
        result.files.append(
            ScannedFile(
                relative_path=path.relative_to(root).as_posix(),
                filename=path.name,
                sha256=digest,
                size_bytes=size,
            )
        )
    return result


def parse_url_listing(text: str) -> list[tuple[str, str]]:
    """解析远程清单。

    每行一个文件：``文件名<TAB>地址``，或者只写地址（文件名取地址最后一段）。
    用 TAB 而不是空格分隔，是因为文件名里带空格太常见了。
    """
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            name, location = line.split("\t", 1)
            name = name.strip()
            location = location.strip()
        else:
            location = line
            name = ""
        parsed = urlparse(location)
        if parsed.scheme not in {"http", "https"}:
            raise SourceError(f"清单里的地址必须是 http/https：{location}")
        if not name:
            # 地址里中文是百分号编码的，直接取最后一段会得到一堆 %E5%8B%BE…，
            # 知识单元的文件名就成这样了，必须解码。
            name = unquote(Path(unquote(parsed.path)).name)
        name = Path(name).name
        if not name:
            raise SourceError(f"无法从地址判断文件名，请写成「文件名<TAB>地址」：{location}")
        if name in seen:
            raise SourceError(f"清单里有重名文件：{name}")
        seen.add(name)
        entries.append((name, location))
    return entries


def scan_url(
    location: str,
    *,
    cache_dir: Path,
    max_bytes: int,
    max_files: int = MAX_FILES_PER_SYNC,
    timeout: float = 30.0,
) -> ScanResult:
    """拉清单并逐个下载到缓存，按真实内容算指纹。

    为什么不只读 ETag：不同对象存储的 ETag 语义不一样（分片上传的是
    "段数-哈希"，不是内容哈希），拿它当指纹会在下一轮把同一份文件判成"已修改"。
    下载一次多花点流量，换来的是比对结果不会骗人。
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    result = ScanResult()
    try:
        with _http_client(timeout, location) as client:
            listing = client.get(location)
            if listing.status_code >= 400:
                raise SourceError(f"拉取远程清单失败（HTTP {listing.status_code}）：{location}")
            entries = parse_url_listing(listing.text)

            kept: set[str] = set()
            for index, (name, url) in enumerate(entries, start=1):
                if len(result.files) >= max_files:
                    result.skipped.append(
                        {
                            "path": name,
                            "reason": f"超过单次同步 {max_files} 份上限，未纳入本次同步",
                        }
                    )
                    continue
                suffix = Path(name).suffix.lower()
                if suffix not in SOURCE_EXTENSIONS:
                    result.skipped.append(
                        {"path": name, "reason": f"不支持的文件类型 {suffix or '（无扩展名）'}"}
                    )
                    continue
                target = cache_dir / f"{index:04d}{suffix}"
                try:
                    size = 0
                    digest = hashlib.sha256()
                    with client.stream("GET", url) as response:
                        if response.status_code >= 400:
                            result.skipped.append(
                                {"path": name, "reason": f"下载失败 HTTP {response.status_code}"}
                            )
                            continue
                        with target.open("wb") as handle:
                            for chunk in response.iter_bytes(1024 * 1024):
                                size += len(chunk)
                                if size > max_bytes:
                                    raise SourceError(
                                        f"{name} 超过单文件 {max_bytes // (1024 * 1024)}MB 限制"
                                    )
                                digest.update(chunk)
                                handle.write(chunk)
                except SourceError:
                    target.unlink(missing_ok=True)
                    raise
                except (httpx.HTTPError, OSError) as exc:
                    target.unlink(missing_ok=True)
                    result.skipped.append({"path": name, "reason": f"下载失败：{exc}"})
                    continue
                if size == 0:
                    target.unlink(missing_ok=True)
                    result.skipped.append({"path": name, "reason": "空文件"})
                    continue
                kept.add(target.name)
                result.files.append(
                    ScannedFile(
                        relative_path=name,
                        filename=name,
                        sha256=digest.hexdigest(),
                        size_bytes=size,
                        local_copy=target,
                    )
                )
    except httpx.HTTPError as exc:
        raise SourceError(f"拉取远程清单失败：{exc}") from exc

    # 清掉上一轮留下的缓存，避免同步目录越用越大。
    for stale in cache_dir.iterdir():
        if stale.is_file() and stale.name not in kept:
            stale.unlink(missing_ok=True)
    return result


def scan_feed(feed: SourceFeed, settings: Settings) -> ScanResult:
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if feed.kind == "folder":
        return scan_folder(Path(feed.location).expanduser(), max_bytes=max_bytes)
    if feed.kind == "url":
        return scan_url(
            feed.location,
            cache_dir=settings.data_dir / "sync-cache" / feed.id,
            max_bytes=max_bytes,
        )
    raise SourceError(f"未知的数据源类型：{feed.kind}")


def diff_against(session: Session, feed_id: str, scanned: list[ScannedFile]) -> Diff:
    known = {
        record.relative_path: record
        for record in session.scalars(select(SourceFile).where(SourceFile.feed_id == feed_id))
    }
    diff = Diff()
    current: set[str] = set()
    for item in scanned:
        current.add(item.relative_path)
        previous = known.get(item.relative_path)
        if previous is None:
            diff.added.append(item)
        elif previous.sha256 != item.sha256:
            diff.modified.append(item)
        else:
            diff.unchanged.append(item)
    for path, record in known.items():
        # 已经标记过"消失"的不再重复上报：否则每跑一次都会说"源里消失 N 份"，
        # 人看到的是一个永远在变化、其实早就不变的数据源。
        if path not in current and record.state == "active":
            diff.removed.append((path, record))
    return diff


def _batch_name(feed: SourceFeed, now) -> str:
    return f"{feed.name} · {now:%m月%d日 %H:%M} 增量"


def _create_batch(session: Session, feed: SourceFeed, settings: Settings) -> Batch:
    """增量批次继承数据源的归属模板，否则处理时匹配不到模板、交付时也分不了类。"""
    now = utcnow()
    batch = Batch(
        name=_batch_name(feed, now),
        workspace_id=feed.workspace_id,
        created_by=feed.created_by,
        scope_type=feed.scope_type,
        industry_code=feed.industry_code,
        industry_name=feed.industry_name,
        chain_code=feed.chain_code,
        chain_name=feed.chain_name,
        enterprise_id=feed.enterprise_id,
        enterprise_name=feed.enterprise_name,
        purpose=feed.purpose,
        template_name=feed.template_name,
        attributes=dict(feed.attributes or {}),
        status="draft",
        source_feed_id=feed.id,
    )
    session.add(batch)
    session.flush()
    return batch


def _store_file(
    settings: Settings, batch: Batch, item: ScannedFile, source_root: Path | None
) -> Path:
    suffix = Path(item.filename).suffix.lower()
    batch_dir = settings.upload_dir / batch.id
    batch_dir.mkdir(parents=True, exist_ok=True)
    target = batch_dir / f"{_random_name()}{suffix}"
    if item.local_copy is not None:
        shutil.copyfile(item.local_copy, target)
    elif source_root is not None:
        shutil.copyfile(source_root / item.relative_path, target)
    else:
        raise SourceError(f"没有可用的原件：{item.relative_path}")
    return target


def _random_name() -> str:
    return uuid.uuid4().hex


def _guess_mime(filename: str) -> str | None:
    return mimetypes.guess_type(filename)[0]


def _attach_files(
    session: Session,
    feed: SourceFeed,
    batch: Batch,
    run: SyncRun,
    diff: Diff,
    settings: Settings,
) -> int:
    """把变化文件落盘并建成资料记录。返回实际新增的资料数。"""
    source_root = Path(feed.location).expanduser() if feed.kind == "folder" else None
    stored: set[str] = set()
    count = 0
    for item in diff.changed:
        try:
            target = _store_file(settings, batch, item, source_root)
        except OSError as exc:
            run.skipped += 1
            run.detail_json.setdefault("skipped", []).append(
                {"path": item.relative_path, "reason": f"复制失败：{exc}"}
            )
            continue
        # 同一批里内容重复的（比如两个目录各放了一份同样的 PDF）只留一份。
        if item.sha256 in stored:
            target.unlink(missing_ok=True)
            continue
        duplicate = session.scalar(
            select(SourceAsset).where(
                SourceAsset.batch_id == batch.id, SourceAsset.sha256 == item.sha256
            )
        )
        if duplicate:
            target.unlink(missing_ok=True)
            continue
        stored.add(item.sha256)
        session.add(
            SourceAsset(
                batch_id=batch.id,
                filename=item.filename,
                stored_path=str(target),
                mime_type=_guess_mime(item.filename),
                size_bytes=item.size_bytes,
                sha256=item.sha256,
                status="uploaded",
                # 源里的相对路径是段落级增量的比对依据：下一次这同一份文件
                # 改了内容，要能找到它上次留下的段落指纹。
                relative_path=item.relative_path,
            )
        )
        count += 1

        record = session.scalar(
            select(SourceFile).where(
                SourceFile.feed_id == feed.id, SourceFile.relative_path == item.relative_path
            )
        )
        if record is None:
            record = SourceFile(
                feed_id=feed.id,
                relative_path=item.relative_path,
                filename=item.filename,
                sha256=item.sha256,
                size_bytes=item.size_bytes,
                state="active",
                last_run_id=run.id,
            )
            session.add(record)
        else:
            record.sha256 = item.sha256
            record.size_bytes = item.size_bytes
            record.filename = item.filename
            record.state = "active"
            record.last_seen_at = utcnow()
            record.last_run_id = run.id

    _touch_unchanged(session, feed.id, diff.unchanged, run.id)

    for _path, record in diff.removed:
        # 源里消失不等于知识该消失：旧内容可能已经被 Agent 引用，
        # 删不删是人的决定，这里只标记，让人在同步记录里看到。
        record.state = "missing"
        record.last_run_id = run.id

    batch.total_assets = count
    return count


def _touch_unchanged(
    session: Session, feed_id: str, items: list[ScannedFile], run_id: str
) -> None:
    """内容没变的文件也要刷新"最后见到时间"，否则以后分不清是没变还是没扫到。

    顺带把"曾经消失、现在又回来了"的记录恢复成 active —— 文件回来了但内容一样，
    没必要重新处理一遍，只需要把状态改对。
    """
    if not items:
        return
    paths = [item.relative_path for item in items]
    records = session.scalars(
        select(SourceFile).where(
            SourceFile.feed_id == feed_id, SourceFile.relative_path.in_(paths)
        )
    )
    for record in records:
        record.last_seen_at = utcnow()
        record.state = "active"
        record.last_run_id = run_id


def _detail(diff: Diff, scan: ScanResult) -> dict[str, Any]:
    def take(items: list[ScannedFile]) -> list[dict[str, Any]]:
        return [
            {"path": item.relative_path, "size": item.size_bytes}
            for item in items[:MAX_DETAIL_ITEMS]
        ]

    return {
        "added": take(diff.added),
        "modified": take(diff.modified),
        "removed": [{"path": path} for path, _ in diff.removed[:MAX_DETAIL_ITEMS]],
        "skipped": scan.skipped[:MAX_DETAIL_ITEMS],
    }


def apply_sync(
    session: Session,
    feed: SourceFeed,
    run: SyncRun,
    scan: ScanResult,
    diff: Diff,
    settings: Settings,
) -> Batch | None:
    """把比对结果落地：有变化才建批次，没有变化就只更新记录。"""
    run.added = len(diff.added)
    run.modified = len(diff.modified)
    run.removed = len(diff.removed)
    run.unchanged = len(diff.unchanged)
    run.skipped = len(scan.skipped)
    run.detail_json = _detail(diff, scan)

    batch: Batch | None = None
    if diff.has_change:
        batch = _create_batch(session, feed, settings)
        attached = _attach_files(session, feed, batch, run, diff, settings)
        if attached == 0:
            # 全都因为内容重复被丢掉了：这个空批次没有意义，不能留在列表里。
            session.delete(batch)
            batch = None
    else:
        # 没有新增/修改时也要把消失的文件标记出来、把还在的文件刷新一遍。
        _touch_unchanged(session, feed.id, diff.unchanged, run.id)
        for _path, record in diff.removed:
            record.state = "missing"
            record.last_run_id = run.id

    parts: list[str] = []
    if diff.added:
        parts.append(f"新增 {len(diff.added)} 份")
    if diff.modified:
        parts.append(f"更新 {len(diff.modified)} 份")
    if diff.removed:
        parts.append(f"源里消失 {len(diff.removed)} 份（知识单元已保留，需要你决定是否下架）")
    # 「跳过」是常驻事实（目录里永远有几个不支持的文件），不能因为它在
    # 就把「没有变化」说成「内容重复」—— 那是两件完全不同的事。
    skip_note = f"另有 {len(scan.skipped)} 份被跳过，详见明细。" if scan.skipped else ""

    if batch is not None:
        message = "，".join(parts) + "。已建立增量批次并开始处理。" + skip_note
    elif diff.has_change:
        message = "，".join(parts) + "。内容与已有资料重复，未建立新批次。" + skip_note
    elif parts:
        message = "，".join(parts) + "。没有需要新增的内容。" + skip_note
    else:
        message = f"没有变化（{len(diff.unchanged)} 份资料与上次一致）。" + skip_note
    run.status = "succeeded"

    run.message = message
    run.batch_id = batch.id if batch else None
    run.finished_at = utcnow()
    feed.last_sync_at = run.finished_at
    feed.last_status = "ok" if run.status == "succeeded" else "failed"
    feed.last_message = message
    if feed.interval_hours > 0:
        feed.next_sync_at = run.finished_at + timedelta(hours=feed.interval_hours)
    else:
        feed.next_sync_at = None
    feed.updated_at = utcnow()
    return batch


def run_sync(
    session_factory: sessionmaker[Session],
    settings: Settings,
    feed_id: str,
    *,
    trigger: str = "schedule",
    job_id: str | None = None,
    enqueue_processing: bool = True,
) -> SyncRun:
    """执行一次同步。

    失败要写进同步记录再把异常抛出去：用户需要知道"这次没同步成功、原因是目录不可达"，
    而不是看见一个安静的"没有变化"。
    """
    with session_factory() as session:
        feed = session.get(SourceFeed, feed_id)
        if feed is None:
            raise SourceError("数据源已被删除")
        run = SyncRun(
            workspace_id=feed.workspace_id,
            feed_id=feed.id,
            trigger=trigger,
            status="running",
        )
        session.add(run)
        feed.last_status = "running"
        feed.updated_at = utcnow()
        session.commit()
        session.refresh(run)
        run_id = run.id
        workspace_id = feed.workspace_id

    try:
        with session_factory() as session:
            feed = session.get(SourceFeed, feed_id)
            run = session.get(SyncRun, run_id)
            if feed is None or run is None:
                raise SourceError("数据源已被删除")
            scan = scan_feed(feed, settings)
            diff = diff_against(session, feed.id, scan.files)
            batch = apply_sync(session, feed, run, scan, diff, settings)
            session.commit()
            batch_id = batch.id if batch else None

        if batch_id and enqueue_processing:
            with session_factory() as session:
                job = enqueue(
                    session,
                    kind=KIND_PROCESS_BATCH,
                    workspace_id=workspace_id,
                    batch_id=batch_id,
                    max_attempts=settings.job_max_attempts,
                )
                session.commit()
                logger.info("增量批次 %s 已入队处理（任务 %s）", batch_id, job.id)
                if settings.job_inline:
                    # 同步模式：同步与处理一次做完，测试脚本按顺序读结果。
                    run_inline(session, settings, job)
    except Exception as exc:
        with session_factory() as session:
            feed = session.get(SourceFeed, feed_id)
            run = session.get(SyncRun, run_id)
            if run is not None:
                run.status = "failed"
                run.message = str(exc)
                run.finished_at = utcnow()
            if feed is not None:
                feed.last_status = "failed"
                feed.last_message = f"同步失败：{exc}"
                feed.last_sync_at = utcnow()
                # 失败不要等一整个周期：目录临时不可达这种情况，一小时后重试就好。
                feed.next_sync_at = (
                    utcnow() + min(RETRY_DELAY, timedelta(hours=feed.interval_hours))
                    if feed.interval_hours > 0
                    else None
                )
                feed.updated_at = utcnow()
            session.commit()
        raise

    with session_factory() as session:
        finished = session.get(SyncRun, run_id)
        if finished is None:
            raise SourceError("同步记录已丢失")
        return finished


def schedule_next(feed: SourceFeed) -> None:
    """按周期重排下次检查时间。interval_hours=0 表示只手动同步，不排期。"""
    if feed.interval_hours > 0 and feed.enabled:
        feed.next_sync_at = utcnow() + timedelta(hours=feed.interval_hours)
    else:
        feed.next_sync_at = None


def due_feeds(session: Session, *, now=None) -> list[SourceFeed]:
    current = now or utcnow()
    return list(
        session.scalars(
            select(SourceFeed).where(
                SourceFeed.enabled.is_(True),
                SourceFeed.interval_hours > 0,
                SourceFeed.next_sync_at.is_not(None),
                SourceFeed.next_sync_at <= current,
            )
        )
    )


class SourceScheduler(threading.Thread):
    """按 next_sync_at 把到期的数据源排进任务队列。

    没有内存定时器：到期时间写在库里，进程重启后错过的周期会被补上。
    多进程同时跑也只是重复入队一次，`enqueue` 的去重键会收敛成同一个任务。
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        tick_seconds: float = 30.0,
    ) -> None:
        super().__init__(name="source-scheduler", daemon=True)
        self.session_factory = session_factory
        self.settings = settings
        self.tick_seconds = max(5.0, tick_seconds)
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        logger.info("数据源调度启动，检查间隔 %.0f 秒", self.tick_seconds)
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001
                # 调度线程死了就再也没人排同步任务，任何异常都只记录不退出。
                logger.exception("数据源调度异常：%s", exc)
            self._stop.wait(self.tick_seconds)
        logger.info("数据源调度停止")

    def tick(self) -> int:
        scheduled = 0
        with self.session_factory() as session:
            for feed in due_feeds(session):
                if find_active_job(
                    session, kind=KIND_SYNC_SOURCE, dedupe_key=DEDUPE_SYNC.format(feed_id=feed.id)
                ):
                    # 已经有任务在跑：把到期时间推后，别每 30 秒看它一眼。
                    schedule_next(feed)
                    session.commit()
                    continue
                self._enqueue(session, feed, trigger="schedule")
                scheduled += 1
            session.commit()
        return scheduled

    def _enqueue(self, session: Session, feed: SourceFeed, *, trigger: str) -> Job:
        from app.services.jobs import enqueue

        job = enqueue(
            session,
            kind=KIND_SYNC_SOURCE,
            workspace_id=feed.workspace_id,
            payload={"feed_id": feed.id, "trigger": trigger},
            dedupe_key=DEDUPE_SYNC.format(feed_id=feed.id),
            max_attempts=1,
        )
        # 入队即推后：否则任务排队期间每轮都会再看它一次。
        schedule_next(feed)
        return job


def start_scheduler(
    session_factory: sessionmaker[Session], settings: Settings
) -> SourceScheduler | None:
    if settings.job_inline or not settings.source_scheduler_enabled:
        return None
    scheduler = SourceScheduler(
        session_factory, settings, tick_seconds=settings.source_tick_seconds
    )
    scheduler.start()
    return scheduler


def stop_scheduler(scheduler: SourceScheduler | None) -> None:
    if scheduler is None:
        return
    scheduler.stop()
    scheduler.join(timeout=5)
