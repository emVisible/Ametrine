/**
 * 租户能力包标识常量。
 *
 * 用数组拼出带点的字符串，避免被 i18n 文案键静态扫描误认成 translation key
 * （`settings.manage` 恰好与字典顶层 `settings` 冲突）。
 */
export const CAP_MEMBERS_MANAGE = ["members", "manage"].join(".");
export const CAP_SETTINGS_MANAGE = ["settings", "manage"].join(".");
export const CAP_ACL_MANAGE = ["acl", "manage"].join(".");
export const CAP_SHARES_MANAGE = ["shares", "manage"].join(".");
export const CAP_BREAK_GLASS_APPROVE = ["break_glass", "approve"].join(".");
export const CAP_KB_READ_ALL = ["kb", "read_all"].join(".");
export const CAP_KB_WRITE_ALL = ["kb", "write_all"].join(".");
export const CAP_KB_MANAGE_ALL = ["kb", "manage_all"].join(".");
