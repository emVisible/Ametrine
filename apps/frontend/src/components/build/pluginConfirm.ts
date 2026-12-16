import type { ConfirmOptions } from "../../hooks/useConfirm";

export async function confirmPluginAction(
  confirm: (options: ConfirmOptions) => Promise<boolean>,
  options: ConfirmOptions,
  run: () => void,
): Promise<boolean> {
  const ok = await confirm(options);
  if (ok) run();
  return ok;
}
