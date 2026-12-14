import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "../../lib/utils";

const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center gap-2 rounded-[6px] border text-sm font-medium transition-[background-color,border-color,color,opacity,transform,box-shadow] duration-150 ease-out active:scale-[0.98] disabled:pointer-events-none disabled:opacity-50 disabled:active:scale-100 [&_svg]:size-4",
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
  };

export function Button({ className, variant, size, asChild = false, ...props }: ButtonProps) {
  const Component = asChild ? Slot : "button";
  return <Component className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}

export { buttonVariants };
