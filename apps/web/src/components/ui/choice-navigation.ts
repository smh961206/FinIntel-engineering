import { isComposingKey } from "../../lib/isComposingKey";
import type { KeyboardEventHandler } from "react";

// 内容切换与分段筛选共用横向键盘操作，沿用各自按钮的点击校验和选中语义。
export function choiceNavigation(
  onKeyDown?: KeyboardEventHandler<HTMLDivElement>,
): KeyboardEventHandler<HTMLDivElement> {
  return (event) => {
    const { key, target, currentTarget } = event;
    const navigation = ["ArrowLeft", "ArrowRight", "Home", "End"].includes(key);
    if (
      navigation &&
      (event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        event.shiftKey ||
        isComposingKey(event.nativeEvent))
    )
      return;

    onKeyDown?.(event);
    if (!navigation || event.defaultPrevented || !(target instanceof HTMLButtonElement)) return;

    const choices = Array.from(
      currentTarget.querySelectorAll<HTMLButtonElement>(
        ':scope > button:is([aria-pressed], [role="tab"]):not(:disabled, [aria-disabled="true"], [hidden])',
      ),
    );
    const current = choices.indexOf(target);
    if (current < 0) return;
    event.preventDefault();
    const step = key === "ArrowLeft" ? -1 : 1;
    const next =
      key === "Home"
        ? choices[0]
        : key === "End"
          ? choices.at(-1)
          : choices[(current + step + choices.length) % choices.length];
    if (!next || next === target) return;
    next.focus();
    next.click();
  };
}
