import { useRef, type RefObject } from "react";

// 入口在 Dialog 外时，记录实际打开抽屉的控件。后续弹窗已经接管焦点时不抢回。
export function useSheetReturnFocus(triggerRef?: RefObject<HTMLElement | null>) {
  const opener = useRef<HTMLElement | null>(null);
  return {
    onOpenAutoFocus() {
      opener.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
    },
    onCloseAutoFocus(event: Event) {
      event.preventDefault();
      const trigger = triggerRef ? triggerRef.current : opener.current;
      if (!trigger?.isConnected || trigger.closest('[aria-hidden="true"], [inert]')) return;
      if (document.activeElement === document.body) trigger.focus({ preventScroll: true });
    },
  };
}
