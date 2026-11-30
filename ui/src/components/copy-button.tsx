import { Copy } from "lucide-react";
import { useToast } from "@/components/toast";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** An icon button that copies `text` and confirms with a toast saying what was copied. */
export function CopyButton({ text, label, done, className }: { text: string; label: string; done: string; className?: string }) {
  const toast = useToast();
  return (
    <Button size="icon" variant="ghost" className={cn("size-7", className)} aria-label={label} title={label} onClick={() => void navigator.clipboard.writeText(text).then(() => toast(done))}>
      <Copy className="size-3.5" aria-hidden />
    </Button>
  );
}
