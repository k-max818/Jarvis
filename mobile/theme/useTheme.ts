import { useEffect, useState } from 'react';
import { AccessibilityInfo, Platform, useColorScheme } from 'react-native';
import { colorsFor, Scheme } from './tokens';

function useHighContrast(): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    if (Platform.OS === 'web' && typeof window !== 'undefined' && window.matchMedia) {
      const mq = window.matchMedia('(prefers-contrast: more)');
      setOn(mq.matches);
      const onChange = (e: MediaQueryListEvent) => setOn(e.matches);
      mq.addEventListener('change', onChange);
      return () => mq.removeEventListener('change', onChange);
    }
    // iOS "Increase Contrast" maps to darker system colors.
    if (Platform.OS === 'ios') {
      AccessibilityInfo.isDarkerSystemColorsEnabled?.().then(setOn);
      const sub = AccessibilityInfo.addEventListener('darkerSystemColorsChanged', setOn);
      return () => sub.remove();
    }
  }, []);
  return on;
}

export function useTheme() {
  // Dark by default (ambient use); follows the system when it reports a scheme.
  const scheme: Scheme = useColorScheme() === 'light' ? 'light' : 'dark';
  const contrast = useHighContrast();
  return { scheme, contrast, c: colorsFor(scheme, contrast) };
}
