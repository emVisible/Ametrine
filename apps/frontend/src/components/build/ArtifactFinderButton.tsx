import { useMutation } from "@tanstack/react-query";
import { buildAPI, type BuildArtifact } from "../../api/build";
import { useI18n } from "../../i18n/context";

/** 在本机 Finder 中显示构建产物；只暴露“显示”动作，不直接打开/执行文件。 */
export function ArtifactFinderButton({
  sessionId,
  artifact,
}: {
  sessionId: string;
  artifact: BuildArtifact;
}) {
  const { t } = useI18n();
  const reveal = useMutation({
    mutationFn: () => buildAPI.revealArtifact(sessionId, artifact.id),
  });
  return (
    <span className="inline-flex flex-col items-end gap-0.5">
      <button
        type="button"
        className="a-btn a-btn-outline !py-0.5 text-[10px]"
        title={t("build.revealInFinder")}
        disabled={reveal.isPending}
        onClick={() => reveal.mutate()}
      >
        {reveal.isPending ? t("common.loading") : t("build.revealInFinder")}
      </button>
      {reveal.isError && (
        <span role="alert" className="max-w-[16rem] text-right text-[10px] text-danger">
          {t("build.revealInFinderFailed", {
            msg: (reveal.error as Error).message,
          })}
        </span>
      )}
    </span>
  );
}
