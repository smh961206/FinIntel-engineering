import { useState, useEffect, type RefObject } from "react";
import { recall } from "./preferences";
export const sizes = [14, 15, 16, 18, 20, 22];
export const spacing = [1.5, 1.6, 1.8, 2, 2.2];
export function useReading(root: RefObject<HTMLDivElement | null>) {
  const [focus, setFocus] = useState(false);
  const [size, setSize] = useState(() => recall("size", 15, sizes));
  const [line, setLine] = useState(() => recall("line", 1.6, spacing));

  useEffect(() => {
    if (!focus || !root.current) return;
    const hidden: Element[] = [];
    for (
      let node: HTMLElement | null = root.current;
      node && node !== document.body;
      node = node.parentElement
    ) {
      for (const other of node.parentElement?.children ?? []) {
        if (other !== node && !other.hasAttribute("inert")) {
          hidden.push(other);
          other.setAttribute("inert", "");
        }
      }
    }
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && !document.querySelector('[role="dialog"]'))
        setFocus(false);
    };
    window.addEventListener("keydown", escape);
    return () => {
      hidden.forEach((node) => node.removeAttribute("inert"));
      window.removeEventListener("keydown", escape);
    };
  }, [focus, root]);
  return { focus, setFocus, size, setSize, line, setLine };
}
