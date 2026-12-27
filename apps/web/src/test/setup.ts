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

export class BrowserEventSource extends EventTarget {
  static readonly CLOSED = 2;
  static instances: BrowserEventSource[] = [];
  readonly url: string;
  readyState = 0;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;

  constructor(url: string | URL) {
    super();
    this.url = String(url);
    BrowserEventSource.instances.push(this);
  }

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
  document.documentElement.classList.remove("dark");
  delete document.documentElement.dataset.theme;
  BrowserEventSource.instances.length = 0;
  server.resetHandlers();
  window.localStorage.clear();
  window.history.replaceState({}, "", "/");
  useLayoutStore.setState({
    sidebarCollapsed: false,
    showPlanned: false,
    favoritePaths: [],
    expandedGroups: {},
    mobileNavigationOpen: false,
    theme: "system",
    tabs: [{ path: "/", title: "总览" }],
    tabHistory: [],
    closedPaths: [],
    closedPinnedPaths: [],
    taskStateFilter: "",
    viewStates: {},
  });
});
afterAll(() => server.close());
