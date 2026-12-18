import { Navigate, useLocation } from "react-router";

/** 旧「个人」页已并入 Amy；保留旧链接与查询参数（如 ?tab=memory）。 */
export default function PersonalRedirect() {
  const location = useLocation();
  const subpath = location.pathname.replace(/^\/personal/, "");
  return (
    <Navigate
      to={{
        pathname: `/amy${subpath}`,
        search: location.search,
        hash: location.hash,
      }}
      replace
    />
  );
}

/** 产品更名前的 /isla 旧链接（含子路径与查询参数）落到 /amy。 */
export function AmyPathRedirect() {
  const location = useLocation();
  const subpath = location.pathname.replace(/^\/isla/, "");
  return (
    <Navigate
      to={{
        pathname: `/amy${subpath}`,
        search: location.search,
        hash: location.hash,
      }}
      replace
    />
  );
}
