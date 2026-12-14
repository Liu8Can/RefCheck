import * as React from "react";
import { cn } from "@/lib/utils";
function Card({ className, ...props }: React.ComponentProps<"div">) {
  return <div data-slot="card" className={cn(
    "bg-card text-card-foreground rounded-xl border border-border shadow-[0_1px_3px_rgba(15,23,42,0.04),0_8px_24px_-12px_rgba(15,23,42,0.08)]",
    className)} {...props} />;
}
export { Card };
