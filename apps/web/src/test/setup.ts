import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterAll, afterEach, beforeAll } from "vitest";

import { useLayoutStore } from "../stores/layoutStore";
import { server } from "./server";

Object.defineProperty(Element.prototype, "scrollIntoView", {
  configurable: true,
  writable: true,
  value: () => undefined,
});

class BrowserEventSource {
  static instances: BrowserEventSource[] = [];
  readonly url: string;
  readyState = 0;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;

  constructor(url: string | URL) {
    this.url = String(url);
    BrowserEventSource.instances.push(this);
  }

  addEventListener(): void {}
  removeEventListener(): void {}
  close(): void {
    this.readyState = 2;
  }
}

Object.defineProperty(globalThis, "EventSource", {
  writable: true,
  value: BrowserEventSource,
});

Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  }),
});

beforeAll(() => server.listen());
afterEach(() => {
  cleanup();
  server.resetHandlers();
  window.localStorage.clear();
  window.history.replaceState({}, "", "/");
  useLayoutStore.setState({
    sidebarCollapsed: false,
    mobileNavigationOpen: false,
    theme: "system",
    tabs: [{ path: "/", title: "总览" }],
    taskStateFilter: "",
  });
});
afterAll(() => server.close());
