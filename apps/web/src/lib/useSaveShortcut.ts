import { isComposingKey } from "./isComposingKey";
import { useEffect, useRef } from "react";

// 只触发原按钮，复用校验、确认与提交中的保护。
export function useSaveShortcut() {
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    function save(event: KeyboardEvent) {
      const button = ref.current;
      if (
        !button ||
        event.defaultPrevented ||
        isComposingKey(event) ||
        !(event.ctrlKey || event.metaKey) ||
        event.altKey ||
        event.shiftKey ||
        event.key.toLowerCase() !== "s" ||
        document.querySelector('[role="dialog"]') ||
        button.closest('[data-pip-outlet="background"]')
      )
        return;
      event.preventDefault();
      if (!event.repeat && !button.matches(":disabled")) button.click();
    }
    window.addEventListener("keydown", save);
    return () => window.removeEventListener("keydown", save);
  }, []);
  return ref;
}
