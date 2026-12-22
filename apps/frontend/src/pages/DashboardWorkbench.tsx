// 概览 → 工作台：PA 任务控制面（看板/健康/详情/控制/预检/时间线）。
// 只在进入本路由时挂载 AmyWorkbench 的轮询，默认概览页不请求 PA 接口。
import { Navigate } from "react-router";
import { useCurrentUser } from "../hooks/useAuth";
import { useI18n } from "../i18n/context";
import { isPersonalTenant } from "../utils/home";
import { Loading, PageHeader } from "../components/ui";
import { OverviewTabs } from "../components/OverviewTabs";
import { AmyWorkbench } from "../components/amy/AmyWorkbench";

export default function DashboardWorkbench() {
  const { t } = useI18n();
  const { data: user, isPending } = useCurrentUser();
  if (isPending) return <Loading />;
  // 工作台原先只存在于 Amy 的 personal 页面；非 personal 租户不暴露入口。
  if (!isPersonalTenant(user)) {
    return <Navigate to="/dashboard" replace />;
  }
  return (
    <div className="mx-auto w-full max-w-[68rem] px-4 py-6 md:px-8">
      <OverviewTabs active="workbench" />
      <PageHeader
        title={t("page.workbench")}
        description={t("amy.workbenchDesc")}
      />
      <AmyWorkbench />
    </div>
  );
}
