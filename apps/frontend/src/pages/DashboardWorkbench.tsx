// 概览 → 工作台：PA 任务控制面（看板/健康/详情/控制/预检/时间线）。
// 只在进入本路由时挂载 AmyWorkbench 的轮询，默认概览页不请求 PA 接口。
import { Navigate, useSearchParams } from "react-router";
import { useCurrentUser } from "../hooks/useAuth";
import { isPersonalTenant } from "../utils/home";
import { Loading, PAGE_CONTAINER } from "../components/ui";
import { OverviewTabs } from "../components/OverviewTabs";
import { AmyWorkbench } from "../components/amy/AmyWorkbench";
import { legacyWorkbenchRedirect } from "../workspace/workspaceState";

export default function DashboardWorkbench() {
  const { data: user, isPending } = useCurrentUser();
  const [params] = useSearchParams();
  if (isPending) return <Loading />;
  // 旧项目工作台入口已并入 PA 项目状态面板；保留链接兼容重定向。
  const legacyTarget = legacyWorkbenchRedirect(params);
  if (legacyTarget) return <Navigate to={legacyTarget} replace />;
  // 工作台原先只存在于 Amy 的 personal 页面；非 personal 租户不暴露入口。
  if (!isPersonalTenant(user)) {
    return <Navigate to="/dashboard" replace />;
  }
  return (
    <div className={PAGE_CONTAINER}>
      <OverviewTabs active="workbench" />
      <AmyWorkbench />
    </div>
  );
}
