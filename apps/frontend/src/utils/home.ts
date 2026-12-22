export function isPersonalTenant(
  user: { tenant_mode?: string | null } | null | undefined,
): boolean {
  return user?.tenant_mode === "personal";
}

export function homePathFor(
  user: { tenant_mode?: string | null } | null | undefined,
): string {
  return isPersonalTenant(user) ? "/amy" : "/dashboard";
}
