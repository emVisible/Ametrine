// src/pages/Forbidden.tsx
import { Link } from "react-router";
import { pageFrame } from "../components/layout";
import { EmptyState } from "../components/ui";
import { ShieldIcon } from "../components/icons";
import { useI18n } from "../i18n/context";

export default function ForbiddenPage() {
  const { t } = useI18n();
  return (
    <div className={pageFrame("narrow")}>
      <div className="a-card">
        <EmptyState
          icon={ShieldIcon}
          title={t("forbidden.title")}
          description={t("forbidden.desc")}
          action={
            <Link to="/dashboard" className="a-btn a-btn-primary">
              {t("forbidden.back")}
            </Link>
          }
        />
      </div>
    </div>
  );
}
