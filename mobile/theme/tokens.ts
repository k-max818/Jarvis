// Jarvis design tokens. One source for color, type, spacing, shape, elevation and motion.
import { Platform, TextStyle } from 'react-native';

export type Scheme = 'light' | 'dark';

const palette = {
  light: {
    bgPrimary: '#F2F2F7',
    bgSecondary: '#FFFFFF',
    bgTertiary: '#E5E5EA',
    labelPrimary: '#000000',
    labelSecondary: 'rgba(60,60,67,0.6)',
    labelTertiary: 'rgba(60,60,67,0.3)',
    fillPrimary: 'rgba(120,120,128,0.20)',
    accent: '#007AFF',
    onAccent: '#FFFFFF',
    success: '#34C759',
    warning: '#FF9500',
    danger: '#FF3B30',
    glassBg: 'rgba(255,255,255,0.55)',
    glassHighlight: 'rgba(255,255,255,0.5)',
    glassBorder: 'transparent',
    shadow: 'rgba(0,0,0,0.12)',
  },
  dark: {
    bgPrimary: '#000000',
    bgSecondary: '#1C1C1E',
    bgTertiary: '#2C2C2E',
    labelPrimary: '#FFFFFF',
    labelSecondary: 'rgba(235,235,245,0.6)',
    labelTertiary: 'rgba(235,235,245,0.3)',
    fillPrimary: 'rgba(120,120,128,0.36)',
    accent: '#0A84FF',
    onAccent: '#FFFFFF',
    success: '#30D158',
    warning: '#FF9F0A',
    danger: '#FF453A',
    glassBg: 'rgba(30,30,30,0.5)',
    glassHighlight: 'rgba(255,255,255,0.15)',
    glassBorder: 'transparent',
    shadow: 'rgba(0,0,0,0.4)',
  },
} as const;

export type Colors = { -readonly [K in keyof (typeof palette)['light']]: string };

// High contrast: solid surfaces, stronger secondary text, visible borders.
const highContrast: Record<Scheme, Partial<Colors>> = {
  light: {
    labelSecondary: 'rgba(60,60,67,0.85)',
    labelTertiary: 'rgba(60,60,67,0.6)',
    glassBg: '#FFFFFF',
    glassBorder: 'rgba(0,0,0,0.5)',
    accent: '#0040DD',
  },
  dark: {
    labelSecondary: 'rgba(235,235,245,0.85)',
    labelTertiary: 'rgba(235,235,245,0.6)',
    glassBg: '#1C1C1E',
    glassBorder: 'rgba(255,255,255,0.5)',
    accent: '#409CFF',
  },
};

export function colorsFor(scheme: Scheme, contrast = false): Colors {
  return { ...palette[scheme], ...(contrast ? highContrast[scheme] : {}) };
}

// Jarvis's signature glow. Only for the assistant indicator and the active edge glow.
export const assistantGradient = ['#0A84FF', '#5E5CE6', '#BF5AF2', '#FF6482', '#FF9F0A'] as const;

export const fonts = {
  text: Platform.select({
    web: '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", system-ui, sans-serif',
    default: undefined, // native system font (SF Pro on iOS, Roboto on Android)
  }),
  mono: Platform.select({
    web: '"SF Mono", ui-monospace, Menlo, monospace',
    ios: 'Menlo',
    default: 'monospace',
  }),
};

const t = (fontSize: number, lineHeight: number, fontWeight: TextStyle['fontWeight']): TextStyle => ({
  fontSize,
  lineHeight,
  fontWeight,
  fontFamily: fonts.text,
});

export const type = {
  largeTitle: t(34, 41, '700'),
  title1: t(28, 34, '700'),
  title2: t(22, 28, '700'),
  title3: t(20, 25, '600'),
  headline: t(17, 22, '600'),
  body: t(17, 22, '400'),
  callout: t(16, 21, '400'),
  subheadline: t(15, 20, '400'),
  footnote: t(13, 18, '400'),
  caption: t(12, 16, '400'),
  code: { fontFamily: fonts.mono, fontSize: 14, lineHeight: 20 } as TextStyle,
  // Live-updating numbers (CPU %, timers) keep a fixed width.
  tabular: { fontVariant: ['tabular-nums'] } as TextStyle,
};

// 4pt grid.
export const space = { xxs: 4, xs: 8, sm: 12, md: 16, lg: 24, xl: 32, xxl: 48 } as const;
export const margin = { phone: 16, desktop: 24 } as const;
export const minTarget = 44;

export const radius = {
  sm: 10,
  md: 14,
  bubble: 20,
  card: 22,
  widget: 24,
  capsule: 999,
} as const;
// Concentric corners: inner radius = outer radius - padding.
export const inner = (outer: number, padding: number) => Math.max(outer - padding, 0);

export function elevation(c: Colors, level: 'none' | 'float' | 'panel') {
  if (level === 'none') return {};
  const [y, blur] = level === 'panel' ? [12, 40] : [8, 32];
  return Platform.select({
    web: { boxShadow: `0 ${y}px ${blur}px ${c.shadow}` } as object,
    default: {
      shadowColor: '#000',
      shadowOpacity: 0.18,
      shadowRadius: blur / 2,
      shadowOffset: { width: 0, height: y },
      elevation: level === 'panel' ? 12 : 8,
    },
  });
}

// Springs (Reanimated withSpring config). Response ~0.35s default, damping ratio from the brief.
export const springs = {
  default: { stiffness: 300, damping: 30, mass: 1 },
  snappy: { stiffness: 420, damping: 38, mass: 1 },
  bouncy: { stiffness: 260, damping: 18, mass: 1 },
} as const;

export const durations = { fast: 120, base: 250, slow: 450, glowFade: 600, idleDrift: 10000, breathe: 1600 } as const;
