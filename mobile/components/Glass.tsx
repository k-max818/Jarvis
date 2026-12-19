// Glass material for the interface layer only (input bar, toolbars, floating buttons).
// Never put Glass on messages or cards, and never nest Glass inside Glass.
import { ReactNode, useEffect, useState } from 'react';
import { AccessibilityInfo, Platform, StyleProp, StyleSheet, View, ViewStyle } from 'react-native';
import { BlurView } from 'expo-blur';
import { elevation } from '../theme/tokens';
import { useTheme } from '../theme/useTheme';

function useReduceTransparency(): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    if (Platform.OS === 'web' && typeof window !== 'undefined' && window.matchMedia) {
      const mq = window.matchMedia('(prefers-reduced-transparency: reduce)');
      setOn(mq.matches);
      const onChange = (e: MediaQueryListEvent) => setOn(e.matches);
      mq.addEventListener('change', onChange);
      return () => mq.removeEventListener('change', onChange);
    }
    if (Platform.OS === 'ios') {
      AccessibilityInfo.isReduceTransparencyEnabled().then(setOn);
      const sub = AccessibilityInfo.addEventListener('reduceTransparencyChanged', setOn);
      return () => sub.remove();
    }
  }, []);
  return on;
}

type Props = {
  children?: ReactNode;
  style?: StyleProp<ViewStyle>;
  // Bigger panels look thicker: more opacity, deeper shadow.
  thick?: boolean;
};

export function Glass({ children, style, thick }: Props) {
  const { scheme, contrast, c } = useTheme();
  const reduceTransparency = useReduceTransparency();
  const solid = contrast || reduceTransparency;
  const flat = StyleSheet.flatten(style) ?? {};
  const borderRadius = flat.borderRadius ?? 0;

  return (
    <View style={[styles.shell, elevation(c, thick ? 'panel' : 'float'), style]}>
      {/* Blur + tint sit in an absolutely-filled, clipped layer so the shadow is not clipped. */}
      <View style={[StyleSheet.absoluteFill, { borderRadius, overflow: 'hidden' }]} pointerEvents="none">
        {solid ? (
          <View style={[StyleSheet.absoluteFill, { backgroundColor: c.bgSecondary }]} />
        ) : (
          <>
            <BlurView
              style={StyleSheet.absoluteFill}
              intensity={thick ? 60 : 45}
              tint={scheme === 'dark' ? 'dark' : 'light'}
              // Android needs this to blur at all; without it the view is only tinted.
              blurMethod="dimezisBlurViewSdk31Plus"
            />
            <View
              style={[
                StyleSheet.absoluteFill,
                { backgroundColor: c.glassBg, opacity: thick ? 0.85 : 0.7 },
              ]}
            />
          </>
        )}
        {/* Inner top highlight. */}
        <View
          style={[
            StyleSheet.absoluteFill,
            {
              borderRadius,
              borderTopWidth: StyleSheet.hairlineWidth * 2,
              borderTopColor: solid ? 'transparent' : c.glassHighlight,
              borderWidth: contrast ? 1 : 0,
              borderColor: c.glassBorder,
            },
          ]}
        />
      </View>
      {children}
    </View>
  );
}

const styles = StyleSheet.create({
  shell: { backgroundColor: 'transparent' },
});
