import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";

import { Spinner } from "./skeleton";
import { cn } from "../../lib/utils";

const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center gap-2 rounded-control border text-sm font-medium transition-[background-color,border-color,color,opacity,transform,box-shadow] duration-150 ease-out active:scale-[0.98] disabled:pointer-events-none disabled:opacity-50 disabled:active:scale-100 [&_svg]:size-4",
  {
    variants: {
      variant: {
        primary: "border-transparent bg-accent text-accent-foreground hover:bg-accent-hover",
        secondary:
          "border-border bg-surface text-ink hover:border-accent/45 hover:bg-surface-muted",
        ghost:
          "border-transparent bg-transparent text-secondary hover:bg-surface-muted hover:text-ink",
        danger: "border-danger/35 bg-surface text-danger hover:bg-danger/10",
      },
      size: {
        default: "h-9 px-3",
        compact: "h-8 px-2.5 text-xs",
        icon: "size-9",
        iconCompact: "size-8",
      },
    },
    defaultVariants: {
      variant: "secondary",
      size: "default",
    },
  },
);

export type ButtonProps = React.ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean;
    loading?: boolean;
    loadingLabel?: string;
  };

export function Button({
  className,
  variant,
  size,
  asChild = false,
  loading = false,
  loadingLabel,
  children,
  ...props
}: ButtonProps) {
  const classes = cn(buttonVariants({ variant, size }), className);
  if (asChild)
    return (
      <Slot className={classes} {...props}>
        {children}
      </Slot>
    );
  return (
    <button
      {...props}
      disabled={props.disabled || loading}
      aria-busy={loading || props["aria-busy"]}
      className={cn(classes, loading && "grid cursor-progress disabled:opacity-90")}
    >
      {loading ? (
        <>
          {/* 同一网格单元按较宽内容定宽，保留原可访问名称。 */}
          <span className="col-start-1 row-start-1 inline-flex items-center justify-center gap-[inherit] opacity-0">
            {children}
          </span>
          <span
            aria-hidden
            className="col-start-1 row-start-1 inline-flex items-center justify-center gap-1 whitespace-nowrap"
          >
            <Spinner />
            {loadingLabel}
          </span>
        </>
      ) : (
        children
      )}
    </button>
  );
}

export { buttonVariants };
