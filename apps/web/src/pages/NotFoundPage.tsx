import { ArrowLeft } from "@phosphor-icons/react";
import { Link } from "react-router-dom";

export function NotFoundPage() {
  return (
    <div className="flex min-h-[45dvh] flex-col items-center justify-center text-center">
      <p className="eyebrow">404</p>
      <h1 className="mt-2 text-[24px] font-medium">这个页面不存在</h1>
      <p className="mt-2 text-[13px] text-muted">链接可能已经失效，或者地址输入有误。</p>
      <Link to="/" className="button-secondary mt-5">
        <ArrowLeft size={16} />
        返回首页
      </Link>
    </div>
  );
}
