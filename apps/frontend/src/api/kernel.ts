import { apiClient } from "./client";

export interface KernelInstalledVersion {
  version: string;
  active: boolean;
  validated: boolean;
}

export interface KernelOperation {
  kind: "update" | "rollback" | string;
  version: string;
  phase: string;
  started_at: string;
}

export interface KernelLastUpdate {
  status: "ok" | "failed" | string;
  kind?: "update" | "rollback" | string;
  version: string;
  previous?: string | null;
  at: string;
  error?: string | null;
  message?: string;
}

export interface KernelStatus {
  active_version: string;
  locked_version: string;
  previous_version: string | null;
  runtime_dir: string;
  runtime_bin: string;
  runtime_present: boolean;
  installed: KernelInstalledVersion[];
  latest_version: string | null;
  available_versions: string[];
  update_available: boolean;
  auto_update: boolean;
  last_checked_at: string | null;
  last_check_error: string | null;
  operation: KernelOperation | null;
  last_update: KernelLastUpdate | null;
}

export const kernelAPI = {
  status: () => apiClient<KernelStatus>("/kernel/dsh"),
  check: () =>
    apiClient<KernelStatus>("/kernel/dsh/check", {
      method: "POST",
    }),
  update: (version?: string) =>
    apiClient<KernelStatus>("/kernel/dsh/update", {
      method: "POST",
      body: { version: version || undefined, confirm: true },
    }),
  rollback: (version?: string) =>
    apiClient<KernelStatus>("/kernel/dsh/rollback", {
      method: "POST",
      body: { version: version || undefined, confirm: true },
    }),
  setAutoUpdate: (autoUpdate: boolean) =>
    apiClient<KernelStatus>("/kernel/dsh/settings", {
      method: "PUT",
      body: { auto_update: autoUpdate },
    }),
};
