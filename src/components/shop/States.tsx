import { Skeleton } from "@/components/ui/skeleton";
import { errorText, isApiError } from "@/lib/api/errors";
import type { ReactNode } from "react";

/** Same footprint as ProductCard (3:4 image + two text lines), so the grid does not jump when data arrives. */
export function ProductCardSkeleton() {
  return (
    <div aria-hidden>
      <Skeleton className="aspect-[3/4] w-full rounded-3xl" />
      <Skeleton className="mt-3 h-3 w-1/3" />
      <Skeleton className="mt-2 h-4 w-3/4" />
      <Skeleton className="mt-2 h-4 w-1/2" />
    </div>
  );
}
export function ProductGridSkeleton({
  count = 8,
  className = "grid grid-cols-2 gap-4 md:grid-cols-3 md:gap-6 lg:grid-cols-4",
}: {
  count?: number;
  className?: string;
}) {
  return (
    <div className={className} role="status" aria-label="در حال بارگذاری">
      {Array.from({ length: count }, (_, i) => (
        <ProductCardSkeleton key={i} />
      ))}
    </div>
  );
}

/** API failure / timeout / offline / unauthorized, always with a way out. Never a blank screen. */
export function ErrorState({
  error,
  onRetry,
  title,
  compact,
  action,
}: {
  error: unknown;
  onRetry?: (() => void) | undefined;
  title?: string;
  compact?: boolean;
  action?: ReactNode;
}) {
  const unauth = isApiError(error) && error.kind === "unauthorized";
  return (
    <div
      role="alert"
      className={`flex flex-col items-center justify-center text-center ${compact ? "py-8" : "py-20"}`}
    >
      <p className="font-display text-2xl">
        {title ?? (unauth ? "نیاز به ورود" : "بارگذاری انجام نشد")}
      </p>
      <p className="mt-2 max-w-sm text-sm text-muted-foreground">{errorText(error)}</p>
      <div className="mt-5 flex items-center gap-3">
        {onRetry && !unauth && (
          <button
            onClick={onRetry}
            className="rounded-full border px-8 py-3 text-sm transition hover:border-foreground"
          >
            تلاش دوباره
          </button>
        )}
        {action}
      </div>
      {isApiError(error) && error.requestId && (
        <p className="mt-4 text-[10px] text-muted-foreground" dir="ltr">
          ref: {error.requestId}
        </p>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  text,
  action,
}: {
  title: string;
  text?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center py-20 text-center">
      <p className="font-display text-2xl">{title}</p>
      {text && <p className="mt-2 max-w-sm text-sm text-muted-foreground">{text}</p>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}
