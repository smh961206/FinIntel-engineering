import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useBookmarks } from "./useBookmarks";

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

it("重点按场次隔离，同秒只保留一个绝对时间，外部删除后不复活", () => {
  const { result, rerender } = renderHook((id: string) => useBookmarks(id), { initialProps: "a" });
  act(() => {
    result.current.update(9012, false);
    result.current.update(9060, false);
    result.current.update(2100, false);
  });
  expect(result.current.marks).toEqual([2100, 9060]);
  rerender("b");
  expect(result.current.marks).toEqual([]);
  rerender("a");
  expect(result.current.marks).toEqual([2100, 9060]);
  localStorage.clear();
  act(() => {
    window.dispatchEvent(new StorageEvent("storage"));
  });
  expect(result.current.marks).toEqual([]);
});
it("写入失败不假报成功，现有收藏继续可读", () => {
  const { result } = renderHook(() => useBookmarks("a"));
  act(() => result.current.update(9012, false));
  vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(() => {
    throw new DOMException("quota");
  });
  act(() => result.current.update(11020, false));
  expect(result.current.marks).toEqual([9012]);
  expect(result.current.error).toMatch(/保存失败/);
  act(() => result.current.update(9012, true));
  expect(result.current.error).toBe("");
  expect(result.current.marks).toEqual([]);
});
it("损坏的本机收藏不覆盖", () => {
  const key = "finintel.live.bookmarks.a";
  localStorage.setItem(key, "[-1]");
  const { result } = renderHook(() => useBookmarks("a"));
  act(() => result.current.update(123, false));
  expect(result.current.error).toMatch(/无法读取/);
  expect(localStorage.getItem(key)).toBe("[-1]");
});
