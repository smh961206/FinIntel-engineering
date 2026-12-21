import { useLayoutEffect } from "react";

import { useLayoutStore } from "../stores/layoutStore";

function applyTheme(theme: "light" | "dark"): void {
  document.documentElement.classList.toggle("dark", theme === "dark");
  document.documentElement.dataset.theme = theme;
  const meta = document.querySelector('meta[name="theme-color"]');
  meta?.setAttribute("content", theme === "dark" ? "#141416" : "#ffffff");
}

export function ThemeController() {
  const preference = useLayoutStore((state) => state.theme);

  useLayoutEffect(() => {
    if (preference !== "system") {
      applyTheme(preference);
      return;
    }
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const update = () => applyTheme(media.matches ? "dark" : "light");
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [preference]);

  return null;
}
