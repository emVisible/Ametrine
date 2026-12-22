import { Redirect } from "expo-router";
import { useSession } from "../src/session/store";

export default function Index() {
  const token = useSession((state) => state.token);
  const hydrated = useSession((state) => state.hydrated);
  if (!hydrated) return null;
  return <Redirect href={token ? "/(tabs)" : "/pair"} />;
}
