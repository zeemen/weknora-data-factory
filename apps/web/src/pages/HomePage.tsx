import {
  ArrowRight,
  Books,
  Buildings,
  Check,
  FileText,
  FolderOpen,
  Sparkle,
  TreeStructure,
  UploadSimple,
  X,
} from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type DragEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { AttributeInput, buildDefaultAttributes } from "../components/AttributeFields";
import { useToast } from "../components/Toast";
import { StatusBadge } from "../components/StatusBadge";
import { EmptyState } from "../components/Feedback";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import {
  formatBytes,
  formatDate,
  getErrorMessage,
  scopeLabels,
  statusMeta,
} from "../lib/format";
import type { BatchAttributes, ComputeLocation, PurposeType, ScopeType } from "../lib/types";

// 加工位置标签：本机（不出内网）/ 云端（按量计费）/ 未启用。
const COMPUTE_TEXT: Record<ComputeLocation, string> = {
  local: "本机",
  cloud: "云端",
  off: "未启用",
  unset: "未配置",
};

const COMPUTE_STYLE: Record<ComputeLocation, string> = {
  local: "border-line bg-canvas text-muted",
  cloud: "border-accent/20 bg-accent-soft text-accent-strong",
  off: "border-line bg-surface text-faint",
  unset: "border-line bg-surface text-faint",
};

const SAMPLE_SOURCE = `# 勾股定理

勾股定理是初中数学的重要知识点。直角三角形两条直角边的平方和等于斜边的平方，即 a² + b² = c²。

## 典型例题

已知直角三角形的两条直角边分别为 3 和 4，求斜边长度。根据勾股定理，斜边长度为 5。

## 易错点

计算时先确认哪一条边是斜边，避免把直角边和斜边混淆。课本例题和使用条件需要结合当前教材版本核对。
`;

const purposeByIndustry: Record<string, PurposeType> = {
  education: "education_tutoring",
  tourism: "tourism_guide",
  other: "general",
};

const scopeIcons = {
  industry: Books,
  chain: TreeStructure,
  enterprise: Buildings,
};

export function HomePage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { can } = useAuth();
  // 只读角色进来也能看，但创建任务的入口要明确关掉，而不是点完再报 403。
  const canWrite = can("batch:write");
  const fileInputRef = useRef<HTMLInputElement>(null);

  const optionsQuery = useQuery({
    queryKey: ["catalog-options"],
    queryFn: api.getOptions,
    staleTime: 10 * 60 * 1000,
  });
  const batchesQuery = useQuery({
    queryKey: ["batches", 6],
    queryFn: () => api.listBatches(6),
  });
  const weknoraQuery = useQuery({
    queryKey: ["weknora-status"],
    queryFn: api.getWeKnoraStatus,
  });
  const capabilitiesQuery = useQuery({
    queryKey: ["capabilities"],
    queryFn: api.getCapabilities,
    staleTime: 10 * 60 * 1000,
  });

  const [scopeType, setScopeType] = useState<ScopeType>("chain");
  const [industryCode, setIndustryCode] = useState("education");
  const [chainCode, setChainCode] = useState("basic-content");
  const [enterpriseId, setEnterpriseId] = useState<string>("demo-education");
  const [purpose, setPurpose] = useState<PurposeType>("education_tutoring");
  const [attributes, setAttributes] = useState<BatchAttributes>({});
  const [batchName, setBatchName] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);
  const [attributesReady, setAttributesReady] = useState(false);

  const options = optionsQuery.data;
  const industry = options?.industries.find((item) => item.code === industryCode);
  const purposeOption = options?.purposes.find((item) => item.code === purpose);
  const currentScope = options?.scopes.find((item) => item.value === scopeType);
  const attributeFields = options?.attribute_fields[purpose] ?? [];

  const availablePurposes = useMemo(() => {
    if (!options) return [];
    if (industryCode === "education") {
      return options.purposes.filter((item) =>
        ["education_tutoring", "general"].includes(item.code),
      );
    }
    if (industryCode === "tourism") {
      return options.purposes.filter((item) => ["tourism_guide", "general"].includes(item.code));
    }
    return options.purposes.filter((item) => item.code === "general");
  }, [industryCode, options]);

  const availableEnterprises = useMemo(() => {
    if (!options) return [];
    return options.enterprises.filter(
      (item) => item.industry === industryCode || industryCode === "other",
    );
  }, [industryCode, options]);

  useEffect(() => {
    if (!options || attributesReady) return;
    setAttributes(buildDefaultAttributes("education_tutoring", options));
    setAttributesReady(true);
  }, [attributesReady, options]);

  const handleIndustryChange = (nextCode: string) => {
    if (!options) return;
    const nextIndustry = options.industries.find((item) => item.code === nextCode);
    if (!nextIndustry) return;
    const nextPurpose = purposeByIndustry[nextCode] ?? "general";
    const nextEnterprise = options.enterprises.find((item) => item.industry === nextCode);
    setIndustryCode(nextCode);
    setChainCode(nextIndustry.chains[0]?.code ?? "");
    setPurpose(nextPurpose);
    setAttributes(buildDefaultAttributes(nextPurpose, options));
    setEnterpriseId(nextEnterprise?.id ?? "demo-enterprise");
  };

  const handlePurposeChange = (nextPurpose: PurposeType) => {
    if (!options) return;
    setPurpose(nextPurpose);
    setAttributes(buildDefaultAttributes(nextPurpose, options));
  };

  const addFiles = (incoming: FileList | File[]) => {
    const next = Array.from(incoming);
    if (!next.length) return;
    const merged = [...files, ...next];
    const unique = merged.filter(
      (file, index, array) =>
        array.findIndex(
          (candidate) =>
            candidate.name === file.name &&
            candidate.size === file.size &&
            candidate.lastModified === file.lastModified,
        ) === index,
    );
    if (unique.length > 20) {
      showToast("单次最多添加 20 份资料。", "error");
      return;
    }
    setFiles(unique);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    addFiles(event.dataTransfer.files);
  };

  const loadSample = () => {
    if (!options) return;
    const sampleFile = new File([SAMPLE_SOURCE], "勾股定理示例.md", {
      type: "text/markdown",
      lastModified: Date.now(),
    });
    setScopeType("chain");
    setIndustryCode("education");
    setChainCode("basic-content");
    setEnterpriseId("demo-education");
    setPurpose("education_tutoring");
    setAttributes(buildDefaultAttributes("education_tutoring", options));
    setFiles([sampleFile]);
    setBatchName("勾股定理示例整理");
    showToast("示例资料已添加，可以直接开始处理。", "success");
  };

  const submitMutation = useMutation({
    mutationFn: async () => {
      if (!files.length) throw new Error("请先添加至少一份资料。");
      const missingField = attributeFields.find(
        (field) => field.required && !String(attributes[field.key] ?? "").trim(),
      );
      if (missingField) throw new Error(`请填写${missingField.label}。`);
      if (!chainCode) throw new Error("请选择产业环节。");

      const batch = await api.createBatch({
        name: batchName.trim() || undefined,
        scope_type: scopeType,
        industry_code: industryCode,
        chain_code: chainCode,
        enterprise_id: scopeType === "industry" ? null : enterpriseId || null,
        purpose,
        attributes,
      });
      try {
        const uploadResult = await api.uploadAssets(batch.id, files);
        if (!uploadResult.accepted.length) {
          throw new Error("资料均已存在，没有新的文件需要处理。");
        }
        await api.processBatch(batch.id);
        if (uploadResult.duplicates.length) {
          showToast(`${uploadResult.duplicates.length} 份重复资料已自动跳过。`, "info");
        }
        return batch;
      } catch (error) {
        navigate(`/batches/${batch.id}`);
        throw error;
      }
    },
    onSuccess: (batch) => {
      queryClient.invalidateQueries({ queryKey: ["batches"] });
      queryClient.invalidateQueries({ queryKey: ["units"] });
      showToast("AI 已开始处理资料。", "success");
      navigate(`/batches/${batch.id}`);
    },
    onError: (error) => showToast(getErrorMessage(error), "error"),
  });

  if (optionsQuery.isLoading) {
    return (
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="panel p-6">
          <div className="skeleton h-7 w-52" />
          <div className="skeleton mt-3 h-4 w-80 max-w-full" />
          <div className="mt-8 grid grid-cols-3 gap-3">
            <div className="skeleton h-24" />
            <div className="skeleton h-24" />
            <div className="skeleton h-24" />
          </div>
          <div className="skeleton mt-6 h-64" />
        </div>
        <div className="panel p-6">
          <div className="skeleton h-5 w-32" />
          <div className="skeleton mt-4 h-44" />
        </div>
      </div>
    );
  }

  if (optionsQuery.isError || !options) {
    return (
      <div className="panel p-8">
        <h1 className="text-[18px] font-medium">首页没有加载成功</h1>
        <p className="mt-2 text-[13px] text-muted">{getErrorMessage(optionsQuery.error)}</p>
        <button type="button" className="button-secondary mt-5" onClick={() => optionsQuery.refetch()}>
          重新加载
        </button>
      </div>
    );
  }

  const canSubmit =
    files.length > 0 &&
    !submitMutation.isPending &&
    attributeFields
      .filter((field) => field.required)
      .every((field) => String(attributes[field.key] ?? "").trim());

  return (
    <div className="space-y-8">
      <section className="flex flex-col gap-5 md:flex-row md:items-end md:justify-between">
        <div className="max-w-[650px]">
          <p className="eyebrow">Agent 知识数据工作台</p>
          <h1 className="mt-2 text-[26px] font-medium leading-[1.25] tracking-[-0.035em] md:text-[32px]">
            把资料放进来，
            <br className="hidden sm:block" />
            剩下的交给 AI。
          </h1>
          <p className="mt-3 max-w-[570px] text-[13px] leading-6 text-muted">
            先确定知识归属，再添加资料。系统会按用途完成清洗、分类和结构化，只把需要确认的问题留给你。
          </p>
        </div>
        <div className="flex items-center gap-2 text-[12px] text-muted">
          <span className="size-1.5 rounded-full bg-success" aria-hidden="true" />
          {weknoraQuery.data?.mock_mode ? "WeKnora 演示模式" : "WeKnora 已连接"}
        </div>
      </section>

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_300px]">
        <section className="panel overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-4 md:px-6">
            <div>
              <h2 className="text-[15px] font-medium">新建数据处理</h2>
              <p className="mt-0.5 text-[12px] text-muted">一条流程完成资料整理和入库准备</p>
            </div>
            <div className="flex items-center gap-1.5 text-[11px] text-muted" aria-label="处理步骤">
              {["知识归属", "资料", "处理"].map((step, index) => (
                <span key={step} className="flex items-center gap-1.5">
                  {index > 0 && <span className="h-px w-4 bg-line-strong" aria-hidden="true" />}
                  <span
                    className={`grid size-5 place-items-center rounded-full border ${
                      index === 0
                        ? "border-accent bg-accent text-white"
                        : "border-line text-faint"
                    }`}
                  >
                    {index + 1}
                  </span>
                  {step}
                </span>
              ))}
            </div>
          </div>

          <form
            className="space-y-6 px-5 py-5 md:px-6 md:py-6"
            onSubmit={(event) => {
              event.preventDefault();
              submitMutation.mutate();
            }}
          >
            <fieldset>
              <legend className="mb-3 text-[13px] font-medium">这批资料属于哪一类知识？</legend>
              <div className="grid gap-2.5 sm:grid-cols-3">
                {options.scopes.map((scope) => {
                  const Icon = scopeIcons[scope.value];
                  const selected = scopeType === scope.value;
                  return (
                    <button
                      key={scope.value}
                      type="button"
                      aria-pressed={selected}
                      onClick={() => setScopeType(scope.value)}
                      className={`relative min-h-[92px] rounded-[11px] border p-3.5 text-left transition-[border-color,background,transform] active:scale-[0.99] ${
                        selected
                          ? "border-accent bg-accent-soft/70"
                          : "border-line bg-surface hover:border-line-strong"
                      }`}
                    >
                      {selected && (
                        <span className="absolute right-3 top-3 grid size-4 place-items-center rounded-full bg-accent text-white">
                          <Check size={10} weight="bold" />
                        </span>
                      )}
                      <Icon
                        size={20}
                        className={selected ? "text-accent-strong" : "text-muted"}
                      />
                      <span className="mt-2 block text-[13px] font-medium">{scope.label}</span>
                      <span className="mt-0.5 block text-[11px] leading-4 text-muted">
                        {scope.description}
                      </span>
                    </button>
                  );
                })}
              </div>
            </fieldset>

            <fieldset className="space-y-4">
              <legend className="mb-3 text-[13px] font-medium">设置知识属性</legend>
              <div className="grid gap-3 sm:grid-cols-2">
                <label>
                  <span className="field-label">所属行业</span>
                  <select
                    className="field"
                    value={industryCode}
                    onChange={(event) => handleIndustryChange(event.target.value)}
                  >
                    {options.industries.map((item) => (
                      <option key={item.code} value={item.code}>
                        {item.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  <span className="field-label">产业环节</span>
                  <select
                    className="field"
                    value={chainCode}
                    onChange={(event) => setChainCode(event.target.value)}
                  >
                    {industry?.chains.map((item) => (
                      <option key={item.code} value={item.code}>
                        {item.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  <span className="field-label">企业主体</span>
                  <select
                    className="field"
                    value={scopeType === "industry" ? "" : enterpriseId}
                    onChange={(event) => setEnterpriseId(event.target.value)}
                    disabled={scopeType === "industry"}
                  >
                    {scopeType === "industry" ? (
                      <option value="">行业知识不绑定企业</option>
                    ) : (
                      <>
                        <option value="">不关联具体企业</option>
                        {availableEnterprises.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.name}
                          </option>
                        ))}
                      </>
                    )}
                  </select>
                </label>
                <label>
                  <span className="field-label">资料用途</span>
                  <select
                    className="field"
                    value={purpose}
                    onChange={(event) =>
                      handlePurposeChange(event.target.value as PurposeType)
                    }
                  >
                    {availablePurposes.map((item) => (
                      <option key={item.code} value={item.code}>
                        {item.name}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="rounded-[10px] border border-line bg-canvas/55 p-3.5">
                <div className="mb-3 flex items-center justify-between gap-3">
                  <span className="text-[12px] font-medium">适用范围</span>
                  <span className="text-[11px] text-faint">用于匹配处理规则和知识过滤</span>
                </div>
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  {attributeFields.map((field) => (
                    <AttributeInput
                      key={field.key}
                      field={field}
                      value={String(attributes[field.key] ?? "")}
                      onChange={(value) =>
                        setAttributes((current) => ({ ...current, [field.key]: value }))
                      }
                    />
                  ))}
                </div>
              </div>
            </fieldset>

            <fieldset>
              <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
                <legend className="text-[13px] font-medium">添加资料</legend>
                <span className="text-[11px] text-faint">支持文档、表格、图片和音视频</span>
              </div>
              <div
                className={`rounded-[11px] border border-dashed px-4 py-6 text-center transition-colors ${
                  dragging
                    ? "border-accent bg-accent-soft"
                    : "border-line-strong bg-canvas/45"
                }`}
                onDragEnter={(event) => {
                  event.preventDefault();
                  setDragging(true);
                }}
                onDragOver={(event) => event.preventDefault()}
                onDragLeave={() => setDragging(false)}
                onDrop={handleDrop}
              >
                <div className="mx-auto grid size-10 place-items-center rounded-full border border-line bg-surface text-muted">
                  <UploadSimple size={20} />
                </div>
                <p className="mt-3 text-[13px] font-medium">拖入文件，或点击选择资料</p>
                <p className="mt-1 text-[11px] text-muted">
                  PDF、Word、Excel、PPT、Markdown、图片、音频和视频
                </p>
                <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                  <button
                    type="button"
                    className="button-secondary min-h-9 px-3 text-[12px]"
                    onClick={() => fileInputRef.current?.click()}
                  >
                    选择资料
                  </button>
                  <button
                    type="button"
                    className="button-quiet text-[12px]"
                    onClick={loadSample}
                  >
                    使用示例资料
                  </button>
                </div>
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  className="hidden"
                  accept=".pdf,.docx,.xlsx,.pptx,.txt,.md,.markdown,.csv,.json,.png,.jpg,.jpeg,.gif,.webp,.mp3,.wav,.m4a,.flac,.ogg,.aac,.aiff,.opus,.mp4,.mov,.mkv,.webm,.avi,.m4v"
                  onChange={(event) => {
                    if (event.target.files) addFiles(event.target.files);
                    event.target.value = "";
                  }}
                />
              </div>

              {files.length > 0 && (
                <div className="mt-3 divide-y divide-line rounded-[10px] border border-line bg-surface">
                  {files.map((file) => (
                    <div
                      key={`${file.name}-${file.size}-${file.lastModified}`}
                      className="flex items-center gap-3 px-3.5 py-2.5"
                    >
                      <FileText size={17} className="shrink-0 text-muted" />
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-[12px] font-medium">{file.name}</p>
                        <p className="text-[10px] text-faint">{formatBytes(file.size)}</p>
                      </div>
                      <button
                        type="button"
                        className="grid size-7 place-items-center rounded-md text-muted hover:bg-canvas hover:text-ink"
                        onClick={() =>
                          setFiles((current) =>
                            current.filter(
                              (candidate) =>
                                !(
                                  candidate.name === file.name &&
                                  candidate.size === file.size &&
                                  candidate.lastModified === file.lastModified
                                ),
                            ),
                          )
                        }
                        aria-label={`移除 ${file.name}`}
                      >
                        <X size={14} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </fieldset>

            <div className="flex flex-col gap-3 border-t border-line pt-5 sm:flex-row sm:items-end sm:justify-between">
              <label className="flex-1 sm:max-w-[360px]">
                <span className="field-label">
                  批次名称 <span className="font-normal text-faint">选填</span>
                </span>
                <input
                  className="field"
                  value={batchName}
                  onChange={(event) => setBatchName(event.target.value)}
                  placeholder="不填写将自动命名"
                  maxLength={160}
                />
              </label>
              <div className="flex flex-col items-start gap-2 sm:items-end">
                <button
                  type="submit"
                  className="button-primary"
                  disabled={!canSubmit || !canWrite}
                >
                  {submitMutation.isPending ? (
                    <>
                      <span className="size-3.5 animate-spin rounded-full border-2 border-white/35 border-t-white" />
                      正在建立任务
                    </>
                  ) : (
                    <>
                      开始 AI 处理
                      <ArrowRight size={16} />
                    </>
                  )}
                </button>
                {!canWrite && (
                  <p className="text-[11.5px] text-muted">
                    当前角色没有创建处理任务的权限，请联系管理员调整角色。
                  </p>
                )}
              </div>
            </div>
          </form>
        </section>

        <aside className="space-y-4 lg:sticky lg:top-24">
          <div className="panel p-5">
            <div className="flex items-center justify-between gap-3">
              <span className="eyebrow">已匹配方案</span>
              <Sparkle size={17} className="text-accent" />
            </div>
            <h2 className="mt-2 text-[15px] font-medium">
              {purposeOption?.template_name ?? "通用知识整理"}
            </h2>
            <p className="mt-1 text-[12px] leading-5 text-muted">{purposeOption?.description}</p>
            <div className="mt-4 border-t border-line pt-3.5">
              <p className="mb-2 text-[11px] text-faint">AI 将自动完成</p>
              <ul className="space-y-2">
                {(purposeOption?.features ?? []).map((feature) => (
                  <li key={feature} className="flex items-start gap-2 text-[12px] text-muted">
                    <Check size={14} className="mt-0.5 shrink-0 text-accent" />
                    {feature}
                  </li>
                ))}
              </ul>
            </div>
            <div className="mt-4 flex items-start gap-2 border-t border-line pt-3 text-[11px] leading-5 text-muted">
              <span
                className={`mt-[7px] size-1.5 shrink-0 rounded-full ${
                  capabilitiesQuery.data?.extractor.engine === "llm" ? "bg-accent" : "bg-line-strong"
                }`}
                aria-hidden="true"
              />
              <span>
                <span className="font-medium text-ink">
                  {capabilitiesQuery.data?.extractor.label ?? "正在检查处理引擎"}
                  {capabilitiesQuery.data?.extractor.model
                    ? ` · ${capabilitiesQuery.data.extractor.model}`
                    : ""}
                </span>
                {capabilitiesQuery.data?.extractor.hint && (
                  <span className="mt-0.5 block text-faint">
                    {capabilitiesQuery.data.extractor.hint}
                  </span>
                )}
              </span>
            </div>
            {capabilitiesQuery.data &&
              [
                { key: "ocr", title: "图片识别未启用", info: capabilitiesQuery.data.ocr },
                { key: "asr", title: "语音转写未启用", info: capabilitiesQuery.data.asr },
                { key: "video", title: "视频画面暂不可读", info: capabilitiesQuery.data.video },
              ]
                .filter((item) => !item.info.available)
                .map((item) => (
                  <div
                    key={item.key}
                    className="mt-2 flex items-start gap-2 border-t border-line pt-3 text-[11px] leading-5 text-muted"
                  >
                    <span
                      className="mt-[7px] size-1.5 shrink-0 rounded-full bg-line-strong"
                      aria-hidden="true"
                    />
                    <span>
                      <span className="font-medium text-ink">{item.title}</span>
                      <span className="mt-0.5 block text-faint">{item.info.hint}</span>
                    </span>
                  </div>
                ))}
            {capabilitiesQuery.data?.compute && (
              <div className="mt-3 border-t border-line pt-3">
                <p className="text-[11px] font-medium text-ink">
                  加工位置 · {capabilitiesQuery.data.compute.label}
                </p>
                <p className="mt-1 text-[11px] leading-5 text-faint">
                  {capabilitiesQuery.data.compute.hint}
                </p>
                <ul className="mt-2 space-y-1">
                  {capabilitiesQuery.data.compute.items.map((item) => (
                    <li key={item.key} className="flex items-start gap-1.5">
                      <span
                        className={`mt-px shrink-0 rounded-full border px-1.5 py-px text-[10px] ${COMPUTE_STYLE[item.location]}`}
                      >
                        {COMPUTE_TEXT[item.location]}
                      </span>
                      <span className="text-[10.5px] leading-5 text-muted">
                        <span className="text-ink">{item.label}</span> · {item.detail}
                      </span>
                    </li>
                  ))}
                </ul>
                <p className="mt-2 text-[10.5px] leading-5 text-faint">
                  {capabilitiesQuery.data.compute.outbound}；{capabilitiesQuery.data.compute.stays_local}
                </p>
              </div>
            )}
          </div>

          <div className="rounded-[var(--radius-card)] border border-line bg-surface p-5">
            <p className="eyebrow">当前知识归属</p>
            <p className="mt-2 text-[13px] font-medium">
              {scopeLabels[scopeType]} · {industry?.name ?? "行业"}
            </p>
            <p className="mt-1 text-[11px] leading-5 text-muted">{currentScope?.visibility}</p>
            <div className="mt-3 flex flex-wrap gap-1.5">
              <span className="rounded-full bg-canvas px-2 py-1 text-[10px] text-muted">
                {industry?.chains.find((item) => item.code === chainCode)?.name ?? "未选环节"}
              </span>
              {scopeType !== "industry" && enterpriseId && (
                <span className="rounded-full bg-canvas px-2 py-1 text-[10px] text-muted">
                  {availableEnterprises.find((item) => item.id === enterpriseId)?.name ??
                    "不关联企业"}
                </span>
              )}
            </div>
            <p className="mt-4 border-t border-line pt-3 text-[11px] leading-5 text-faint">
              这些属性会自动继承到每份资料，用于处理模板、分类和权限隔离。
            </p>
          </div>
        </aside>
      </div>

      <section>
        <div className="mb-3 flex items-end justify-between gap-3">
          <div>
            <h2 className="text-[15px] font-medium">最近处理</h2>
            <p className="mt-0.5 text-[12px] text-muted">继续检查或查看刚刚处理的资料</p>
          </div>
          <Link to="/tasks" className="button-quiet text-[12px]">
            全部任务
            <ArrowRight size={14} />
          </Link>
        </div>
        <div className="panel overflow-hidden">
          {batchesQuery.isLoading ? (
            <div className="space-y-0">
              {[0, 1, 2].map((item) => (
                <div key={item} className="border-b border-line p-4 last:border-b-0">
                  <div className="skeleton h-4 w-56" />
                  <div className="skeleton mt-2 h-3 w-36" />
                </div>
              ))}
            </div>
          ) : batchesQuery.isError ? (
            <p className="px-5 py-8 text-center text-[12px] text-muted">
              最近任务暂时无法加载，不影响新建处理。
            </p>
          ) : batchesQuery.data?.length ? (
            <div>
              {batchesQuery.data.map((batch) => (
                <Link
                  key={batch.id}
                  to={`/batches/${batch.id}`}
                  className="grid gap-2 border-b border-line px-4 py-3.5 transition-colors last:border-b-0 hover:bg-canvas/60 sm:grid-cols-[minmax(0,1.4fr)_minmax(0,0.9fr)_auto] sm:items-center sm:gap-4"
                >
                  <div className="min-w-0">
                    <p className="truncate text-[13px] font-medium">{batch.name}</p>
                    <p className="mt-0.5 text-[11px] text-faint">
                      {batch.total_assets} 份资料 · {batch.total_units} 个知识片段 ·{" "}
                      {formatDate(batch.created_at, true)}
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    <span className="rounded-full bg-canvas px-2 py-0.5 text-[10px] text-muted">
                      {scopeLabels[batch.scope_type]}
                    </span>
                    <span className="rounded-full bg-canvas px-2 py-0.5 text-[10px] text-muted">
                      {batch.industry_name}
                    </span>
                  </div>
                  <StatusBadge status={batch.status} />
                </Link>
              ))}
            </div>
          ) : (
            <EmptyState
              title="还没有处理记录"
              description="添加第一批资料，系统会在这里保留批次、处理结果和交付状态。"
              action={
                <button type="button" className="button-secondary" onClick={loadSample}>
                  <FolderOpen size={16} />
                  使用示例资料体验
                </button>
              }
            />
          )}
        </div>
        {batchesQuery.data?.[0] && (
          <p className="mt-2 text-[11px] text-faint">
            最近任务状态：{statusMeta[batchesQuery.data[0].status].hint}
          </p>
        )}
      </section>
    </div>
  );
}
