import { CircleCheck, X } from "lucide-react";
import * as React from "react";

interface Toast {
  id: number;
  text: string;
}
const Context = React.createContext<(text: string) => void>(() => undefined);

/** How long a result stays on screen while the pointer and focus are elsewhere. */
export const TOAST_MS = 6000;

/** The one place action results appear; it outlives the button or page that asked, so a refetch cannot hide an answer. */
export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [toasts, setToasts] = React.useState<Toast[]>([]);
  const next = React.useRef(0);
  const push = React.useCallback((text: string) => {
    const id = next.current++;
    setToasts((now) => [...now, { id, text }]);
  }, []);
  const dismiss = React.useCallback((id: number) => setToasts((now) => now.filter((t) => t.id !== id)), []);
  return (
    <Context.Provider value={push}>
      {children}
      <div role="status" aria-live="polite" className="fixed bottom-4 right-4 z-50 grid max-h-[50dvh] max-w-[calc(100vw-2rem)] gap-2 overflow-auto sm:max-w-sm">
        {toasts.map((toast) => <ToastItem key={toast.id} toast={toast} dismiss={dismiss} />)}
      </div>
    </Context.Provider>
  );
}

/** A result that leaves on its own after `TOAST_MS`, but never while it is pointed at or focused. */
function ToastItem({ toast, dismiss }: { toast: Toast; dismiss: (id: number) => void }) {
  const [pointed, setPointed] = React.useState(false);
  const box = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (pointed) return;
    let timer = 0;
    const leave = () => {
      // Focus inside the toast (on its Dismiss button, say) keeps it until focus moves on.
      if (box.current?.contains(document.activeElement)) timer = window.setTimeout(leave, TOAST_MS);
      else dismiss(toast.id);
    };
    timer = window.setTimeout(leave, TOAST_MS);
    return () => window.clearTimeout(timer);
  }, [pointed, toast.id, dismiss]);
  return (
    <div ref={box} className="flex items-start gap-3 rounded-lg border border-border-strong bg-surface p-3 text-sm shadow-xl"
      onPointerEnter={() => setPointed(true)} onPointerLeave={() => setPointed(false)}>
      <CircleCheck aria-hidden className="mt-0.5 size-4 shrink-0 text-ok" />
      <p className="m-0 min-w-0 flex-1 break-words">{toast.text}</p>
      <button type="button" aria-label="Dismiss" className="flex min-h-6 min-w-6 shrink-0 items-center justify-center cursor-pointer rounded-sm p-0.5 [@media(any-pointer:coarse)]:min-h-11 [@media(any-pointer:coarse)]:min-w-11 text-muted hover:text-fg" onClick={() => dismiss(toast.id)}>
        <X aria-hidden className="size-4" />
      </button>
    </div>
  );
}

export const useToast = () => React.useContext(Context);
