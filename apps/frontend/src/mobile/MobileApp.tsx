import { useEffect } from "react";
import { Navigate, useLocation, useParams } from "react-router";
import { useI18n } from "../i18n/context";
import { applyDocumentTitle } from "../utils/pageTitles";
import { useMobileAuthStore } from "../stores/useMobileAuthStore";
import { MobileShell } from "./MobileShell";
import { PairPage } from "./PairPage";
import { InboxPage } from "./InboxPage";
import { TaskDetailPage } from "./TaskDetailPage";

/** `/m`、`/m/pair`、`/m/tasks/:taskId` 共用入口：不挂桌面 AppLayout / JWT 守卫。 */
export default function MobileApp() {
  const { t } = useI18n();
  const location = useLocation();
  const { taskId } = useParams<{ taskId?: string }>();
  const token = useMobileAuthStore((state) => state.token);
  const isPair = location.pathname === "/m/pair";

  useEffect(() => {
    applyDocumentTitle(t("mobile.pageTitle"));
  }, [t]);

  if (isPair) return <PairPage />;
  if (!token) return <Navigate to="/m/pair" replace />;

  const isDetail = location.pathname.startsWith("/m/tasks/");
  return (
    <MobileShell>
      {isDetail ? (
        <TaskDetailPage key={taskId || ""} taskId={taskId} />
      ) : (
        <InboxPage />
      )}
    </MobileShell>
  );
}
