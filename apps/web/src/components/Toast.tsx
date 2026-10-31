import { CheckCircle, Info, WarningCircle, X } from "@phosphor-icons/react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

type ToastTone = "success" | "error" | "info";

interface ToastItem {
  id: number;
  message: string;
  tone: ToastTone;
}

interface ToastContextValue {
  showToast: (message: string, tone?: ToastTone) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextId = useRef(1);
  const timers = useRef<number[]>([]);

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id));
  }, []);

  const showToast = useCallback(
    (message: string, tone: ToastTone = "info") => {
      const id = nextId.current++;
      setItems((current) => [...current.slice(-2), { id, message, tone }]);
      const timer = window.setTimeout(() => dismiss(id), 4200);
      timers.current.push(timer);
    },
    [dismiss],
  );

  useEffect(() => {
    return () => {
      timers.current.forEach((timer) => window.clearTimeout(timer));
    };
  }, []);

  const value = useMemo(() => ({ showToast }), [showToast]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        className="fixed bottom-4 right-4 z-50 flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2"
        aria-live="polite"
        aria-atomic="false"
      >
        {items.map((item) => {
          const Icon =
            item.tone === "success" ? CheckCircle : item.tone === "error" ? WarningCircle : Info;
          const toneClass =
            item.tone === "error"
              ? "border-danger/30 bg-danger-soft text-danger"
              : item.tone === "success"
                ? "border-success/25 bg-success-soft text-success"
                : "border-line-strong bg-surface text-ink";
          return (
            <div
              key={item.id}
              className={`flex items-start gap-3 rounded-[10px] border px-4 py-3 text-[13px] ${toneClass}`}
              role="status"
            >
              <Icon size={18} weight="fill" className="mt-0.5 shrink-0" />
              <p className="min-w-0 flex-1 leading-5">{item.message}</p>
              <button
                type="button"
                className="shrink-0 opacity-70 hover:opacity-100"
                onClick={() => dismiss(item.id)}
                aria-label="关闭提示"
              >
                <X size={15} />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) throw new Error("useToast 必须在 ToastProvider 内使用");
  return context;
}
