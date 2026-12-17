import { createContext, useContext } from "react";

import type { CredentialPlatform } from "../api/credentials";

export type AuthPanel = CredentialPlatform | "all" | null;

export const PlatformAuthContext = createContext<{
  panel: AuthPanel;
  setPanel: (panel: AuthPanel) => void;
} | null>(null);

export function usePlatformAuthPanel() {
  const panel = useContext(PlatformAuthContext);
  if (!panel) throw new Error("平台授权面板需要应用外壳");
  return panel;
}
