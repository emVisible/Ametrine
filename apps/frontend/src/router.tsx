// src/router.tsx
import { createBrowserRouter, Navigate } from "react-router";
import AppLayout from "./components/AppLayout";
import { ProtectedRoute } from "./components/ProtectedRoute";
import LoginPage from "./pages/Login";
import RegisterPage from "./pages/Register";
import { pageView } from "./pageView";
import HomeRedirect from "./components/HomeRedirect";
import PersonalRedirect, { AmyPathRedirect } from "./components/PersonalRedirect";
import {
  loadAccessPage,
  loadBuildPage,
  loadDashboard,
  loadDashboardWorkbench,
  loadForbidden,
  loadAmyPage,
  loadInferencePage,
  loadMobileApp,
  loadProfile,
  loadQueuePage,
  loadPersonalHousePage,
  loadPersonalDayPage,
  loadPersonalArchivePage,
  loadSettings,
  loadTenantDetailPage,
  loadVectorPage,
} from "./pageLoaders";


// 加载器定义在 pageLoaders.ts，AppLayout 要用同一批引用做空闲预取；
// 放这里会形成 router → AppLayout → router 的循环依赖。
export const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  { path: "/register", element: <RegisterPage /> },
  // 移动收件箱 PWA：独立于桌面 JWT 守卫/布局，凭配对设备令牌访问受限 /api/mobile/*。
  { path: "/m", element: pageView(loadMobileApp) },
  { path: "/m/pair", element: pageView(loadMobileApp) },
  { path: "/m/tasks/:taskId", element: pageView(loadMobileApp) },
  {
    element: <ProtectedRoute />,
    children: [
      {
        element: <AppLayout />,
        children: [
          { index: true, element: <HomeRedirect /> },
          { path: "/dashboard", element: pageView(loadDashboard) },
          { path: "/dashboard/workbench", element: pageView(loadDashboardWorkbench) },
          { path: "/isla", element: <AmyPathRedirect /> },
          { path: "/isla/*", element: <AmyPathRedirect /> },
          { path: "/amy", element: pageView(loadAmyPage) },
          { path: "/amy/house", element: pageView(loadPersonalHousePage) },
          { path: "/amy/day", element: pageView(loadPersonalDayPage) },
          { path: "/amy/archive", element: pageView(loadPersonalArchivePage) },
          { path: "/personal", element: <PersonalRedirect /> },
          { path: "/personal/*", element: <PersonalRedirect /> },
          { path: "/profile", element: pageView(loadProfile) },
          { path: "/settings", element: pageView(loadSettings) },
          { path: "/chat/*", element: <Navigate to="/amy" replace /> },
          { path: "/rag/*", element: <Navigate to="/amy" replace /> },
          // 构建页复用同一个 loader：/build、会话子路径与插件工坊是同一份分片。
          { path: "/build", element: pageView(loadBuildPage) },
          { path: "/build/workbench", element: <Navigate to="/dashboard/workbench" replace /> },
          { path: "/build/plugins", element: pageView(loadBuildPage) },
          { path: "/build/:sessionId", element: pageView(loadBuildPage) },
          // 知识库控制台的三级下钻由 URL 承载，刷新与分享都能回到同一位置。
          // 三条路由复用同一个 loader 引用 → 同一份 lazy → 下钻时页面不再被重建。
          { path: "/admin/vector", element: pageView(loadVectorPage) },
          { path: "/admin/vector/:dbId", element: pageView(loadVectorPage) },
          { path: "/admin/vector/:dbId/:colId", element: pageView(loadVectorPage) },
          {
            element: <ProtectedRoute requiredRoles={["admin"]} />,
            children: [
              { path: "/admin/access", element: pageView(loadAccessPage) },
              // 回答质量队列：并入知识库板块的二级页，仍由管理员守卫把关；
              // 旧收藏/外链 /admin/queue 永久跳到新地址。
              { path: "/admin/vector/quality", element: pageView(loadQueuePage) },
              { path: "/admin/queue", element: <Navigate to="/admin/vector/quality" replace /> },
              { path: "/admin/personal", element: <Navigate to="/admin/access?tab=personal" replace /> },
              // 模型推理：用哪个模型答题不再靠改 .env + 重启，也不再有「点了没反应」的加载。
              { path: "/admin/inference", element: pageView(loadInferencePage) },
              // 租户子页面：成员归属、该租户知识库的授权都在这里管，
              // 可分享、可后退，不用把两层折叠状态猜回来。
              {
                path: "/admin/tenants/:tenantId",
                element: pageView(loadTenantDetailPage),
              },
            ],
          },
          { path: "/403", element: pageView(loadForbidden) },
          { path: "*", element: <Navigate to="/dashboard" replace /> },
        ],
      },
    ],
  },
]);
