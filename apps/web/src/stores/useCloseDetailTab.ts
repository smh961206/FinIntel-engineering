import { useLocation, useNavigate } from "react-router-dom";
import { useLayoutStore } from "./layoutStore";

export function useCloseDetailTab() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const closeTab = useLayoutStore((state) => state.closeTab);

  return (listPath: string) => {
    // 操作完成可能晚于用户切换标签。只在仍查看目标时切换列表。
    const active = window.location.pathname === pathname;
    closeTab(pathname, "invalid");
    if (active) void navigate(listPath, { replace: true });
  };
}
