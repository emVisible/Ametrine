// 概览板块的二级导航：系统概览与 PA 工作台同属「概览」入口。
// 工作台只对 personal 租户开放（原来只存在于 Amy 的 personal 页面里）。
import { useNavigate } from "react-router";
import { useI18n } from "../i18n/context";
import { Tabs } from "./ui";

export type OverviewTab = "overview" | "workbench";

export function OverviewTabs({
  active,
  className = "mb-4",
}: {
  active: OverviewTab;
  className?: string;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  return (
    <Tabs
      ariaLabel={t("dash.tabsAria")}
      value={active}
      onChange={(next) =>
        navigate(next === "workbench" ? "/dashboard/workbench" : "/dashboard")
      }
      items={[
        { key: "overview", label: t("page.dashboard") },
        { key: "workbench", label: t("page.workbench") },
      ]}
      className={className}
    />
  );
}
