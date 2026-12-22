import { useColorScheme } from "react-native";

export interface ThemeColors {
  canvas: string;
  surface: string;
  surfaceSunken: string;
  line: string;
  ink: string;
  inkMuted: string;
  inkSubtle: string;
  accent: string;
  accentSoft: string;
  accentInk: string;
  danger: string;
  dangerSoft: string;
  warning: string;
  warningSoft: string;
  success: string;
  successSoft: string;
  inkInverse: string;
}

/** 与 Ametrine 网页设计令牌同源（apps/frontend/src/index.css）的浅/深色值。 */
export const palette: { light: ThemeColors; dark: ThemeColors } = {
  light: {
    canvas: "#f6f7f9",
    surface: "#ffffff",
    surfaceSunken: "#f1f3f6",
    line: "#e2e5ec",
    ink: "#16181d",
    inkMuted: "#47505f",
    inkSubtle: "#5f6878",
    accent: "#5a4bd4",
    accentSoft: "#eae6fb",
    accentInk: "#4636b8",
    danger: "#b42318",
    dangerSoft: "#fdeceb",
    warning: "#a15c07",
    warningSoft: "#fbf3e4",
    success: "#157f3c",
    successSoft: "#e8f6ee",
    inkInverse: "#ffffff",
  },
  dark: {
    canvas: "#0c0e12",
    surface: "#14161b",
    surfaceSunken: "#101217",
    line: "#262b35",
    ink: "#e8eaef",
    inkMuted: "#99a2b3",
    inkSubtle: "#8a94a8",
    accent: "#9c8ff5",
    accentSoft: "#1d1b33",
    accentInk: "#b6acfa",
    danger: "#f97066",
    dangerSoft: "#2c1615",
    warning: "#f0b96a",
    warningSoft: "#2b2216",
    success: "#5cd68d",
    successSoft: "#12271b",
    inkInverse: "#0c0e12",
  },
};

export const radii = { sm: 8, md: 12, lg: 16, pill: 999 };
export const spacing = { xs: 4, sm: 8, md: 12, lg: 16, xl: 24 };

export function useThemeColors(): ThemeColors {
  const scheme = useColorScheme();
  return scheme === "dark" ? palette.dark : palette.light;
}
