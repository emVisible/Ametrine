// 知识库板块的二级导航：知识库列表与回答质量队列同属「知识库」入口，
// 顶级侧栏只保留一个入口；队列仍是管理员专属路由 /admin/vector/quality。
import { useNavigate } from "react-router";
import { useI18n } from "../i18n/context";
import { Tabs } from "./ui";

export type KnowledgeTab = "vector" | "queue";

export function KnowledgeTabs({
  active,
  className = "mb-4",
}: {
  active: KnowledgeTab;
  className?: string;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  return (
    <Tabs
      ariaLabel={t("admin.vector.sectionTabsAria")}
      value={active}
      onChange={(next) =>
        navigate(next === "queue" ? "/admin/vector/quality" : "/admin/vector")
      }
      items={[
        { key: "vector", label: t("page.vector") },
        { key: "queue", label: t("page.queue") },
      ]}
      className={className}
    />
  );
}
