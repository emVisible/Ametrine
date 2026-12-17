import { Navigate, useLocation } from "react-router";

/** 旧「个人」页已并入 Isla；保留旧链接与查询参数（如 ?tab=memory）。 */
export default function PersonalRedirect() {
  const location = useLocation();
  const subpath = location.pathname.replace(/^\/personal/, "");
  return (
    <Navigate
      to={{
        pathname: `/isla${subpath}`,
        search: location.search,
        hash: location.hash,
      }}
      replace
    />
  );
}
