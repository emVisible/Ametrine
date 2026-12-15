import { Navigate, useParams } from "react-router";

// 旧的 /chat 地址不再有独立页面：对话已并入检索页（输入框上方切换是否检索）。
// 保留这个重定向是为了书签、历史消息跳转与外部链接不 404。
export default function LegacyChatRedirect() {
  const { convId } = useParams<{ convId?: string }>();
  return <Navigate to={convId ? `/rag/${convId}` : "/rag"} replace />;
}
