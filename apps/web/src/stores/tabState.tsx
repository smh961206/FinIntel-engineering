import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";

import { useLayoutStore } from "./layoutStore";

export const TabIdentityContext = createContext<string | null>(null);

export function useTabIdentity(): string | null {
  return useContext(TabIdentityContext);
}

function decode<T>(raw: string | undefined, fallback: T): T {
  if (raw === undefined) return fallback;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

export function readTabValue<T>(tab: string | null, key: string, fallback: T): T {
  if (tab === null) return fallback;
  return decode(useLayoutStore.getState().viewStates[tab]?.values[key], fallback);
}

/** 将筛选、搜索和面板选项写入当前应用标签；脱离应用外壳的单元组件保留本地状态。 */
export function useTabState<T>(key: string, fallback: T): [T, Dispatch<SetStateAction<T>>] {
  const identity = useTabIdentity();
  const raw = useLayoutStore((state) =>
    identity === null ? undefined : state.viewStates[identity]?.values[key],
  );
  const setTabValue = useLayoutStore((state) => state.setTabValue);
  const [local, setLocal] = useState(fallback);
  const value = useMemo(
    () => (identity === null ? local : decode(raw, fallback)),
    [fallback, identity, local, raw],
  );
  const setValue = useCallback<Dispatch<SetStateAction<T>>>(
    (next) => {
      const update = typeof next === "function" ? (next as (previous: T) => T)(value) : next;
      if (identity === null) setLocal(update);
      else setTabValue(identity, key, JSON.stringify(update));
    },
    [identity, key, setTabValue, value],
  );
  return [value, setValue];
}
