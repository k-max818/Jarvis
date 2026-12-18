import { useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  SafeAreaView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { StatusBar } from 'expo-status-bar';
import AsyncStorage from '@react-native-async-storage/async-storage';

type Msg = { role: 'user' | 'assistant'; content: string };
type Settings = { url: string; apiKey: string; model: string };

const SETTINGS_KEY = 'jarvis.settings';
const DEFAULTS: Settings = { url: 'http://100.125.52.112:8000', apiKey: '', model: 'qwen3.5:2b' };
// A small model on a laptop CPU can take minutes for a long answer.
const TIMEOUT_MS = 5 * 60 * 1000;

async function askJarvis(s: Settings, history: Msg[]): Promise<string> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  try {
    const res = await fetch(`${s.url.replace(/\/+$/, '')}/v1/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${s.apiKey}` },
      // React Native fetch cannot stream response bodies, so ask for one reply.
      body: JSON.stringify({ model: s.model, messages: history, stream: false }),
      signal: ctrl.signal,
    });
    if (res.status === 401) throw new Error('Wrong or missing API key. Check settings.');
    if (!res.ok) throw new Error(`Server error ${res.status}: ${await res.text()}`);
    const data = await res.json();
    return data?.choices?.[0]?.message?.content ?? '(empty reply)';
  } catch (e: any) {
    if (e?.name === 'AbortError') throw new Error('Jarvis took too long to answer.');
    if (e instanceof TypeError) {
      throw new Error('Cannot reach Jarvis. Is the server running and Tailscale on?');
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

export default function App() {
  const [settings, setSettings] = useState<Settings>(DEFAULTS);
  const [showSettings, setShowSettings] = useState(false);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const list = useRef<FlatList<Msg>>(null);

  useEffect(() => {
    AsyncStorage.getItem(SETTINGS_KEY).then((raw) => {
      const saved = raw ? { ...DEFAULTS, ...JSON.parse(raw) } : DEFAULTS;
      setSettings(saved);
      if (!saved.apiKey) setShowSettings(true);
    });
  }, []);

  const saveSettings = async () => {
    await AsyncStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
    setShowSettings(false);
  };

  const send = async () => {
    const text = input.trim();
    if (!text || busy) return;
    const history: Msg[] = [...messages, { role: 'user', content: text }];
    setMessages(history);
    setInput('');
    setError('');
    setBusy(true);
    try {
      const reply = await askJarvis(settings, history);
      setMessages([...history, { role: 'assistant', content: reply }]);
    } catch (e: any) {
      setError(e.message ?? String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <SafeAreaView style={styles.root}>
      <StatusBar style="light" />
      <View style={styles.header}>
        <Text style={styles.title}>Jarvis</Text>
        <Pressable
          accessibilityRole="button"
          accessibilityLabel="Settings"
          onPress={() => setShowSettings((v) => !v)}
          style={styles.headerBtn}
        >
          <Text style={styles.headerBtnText}>{showSettings ? 'Close' : 'Settings'}</Text>
        </Pressable>
      </View>

      {showSettings ? (
        <View style={styles.settings}>
          <Text style={styles.label}>Server URL</Text>
          <TextInput
            style={styles.field}
            value={settings.url}
            onChangeText={(url) => setSettings({ ...settings, url })}
            autoCapitalize="none"
            autoCorrect={false}
            keyboardType="url"
          />
          <Text style={styles.label}>API key</Text>
          <TextInput
            style={styles.field}
            value={settings.apiKey}
            onChangeText={(apiKey) => setSettings({ ...settings, apiKey: apiKey.trim() })}
            autoCapitalize="none"
            autoCorrect={false}
            secureTextEntry
          />
          <Text style={styles.label}>Model</Text>
          <TextInput
            style={styles.field}
            value={settings.model}
            onChangeText={(model) => setSettings({ ...settings, model })}
            autoCapitalize="none"
            autoCorrect={false}
          />
          <Pressable accessibilityRole="button" style={styles.sendBtn} onPress={saveSettings}>
            <Text style={styles.sendText}>Save</Text>
          </Pressable>
        </View>
      ) : (
        <KeyboardAvoidingView
          style={styles.flex}
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        >
          <FlatList
            ref={list}
            style={styles.flex}
            contentContainerStyle={styles.list}
            data={messages}
            keyExtractor={(_, i) => String(i)}
            onContentSizeChange={() => list.current?.scrollToEnd({ animated: true })}
            ListEmptyComponent={<Text style={styles.empty}>Ask Jarvis anything.</Text>}
            renderItem={({ item }) => (
              <View style={[styles.bubble, item.role === 'user' ? styles.user : styles.bot]}>
                <Text style={styles.bubbleText} selectable>
                  {item.content}
                </Text>
              </View>
            )}
          />
          {busy && <ActivityIndicator style={styles.spinner} color="#7dd3fc" />}
          {!!error && <Text style={styles.error}>{error}</Text>}
          <View style={styles.inputRow}>
            <TextInput
              style={[styles.field, styles.flex]}
              value={input}
              onChangeText={setInput}
              placeholder="Message Jarvis"
              placeholderTextColor="#64748b"
              onSubmitEditing={send}
              returnKeyType="send"
              editable={!busy}
            />
            <Pressable
              accessibilityRole="button"
              accessibilityLabel="Send"
              style={[styles.sendBtn, busy && styles.disabled]}
              onPress={send}
              disabled={busy}
            >
              <Text style={styles.sendText}>Send</Text>
            </Pressable>
          </View>
        </KeyboardAvoidingView>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#0b1220', paddingTop: Platform.OS === 'android' ? 32 : 0 },
  flex: { flex: 1 },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#1e293b',
  },
  title: { color: '#e2e8f0', fontSize: 22, fontWeight: '700' },
  headerBtn: { padding: 8 },
  headerBtnText: { color: '#7dd3fc', fontSize: 16 },
  settings: { padding: 16, gap: 8, width: '100%', maxWidth: 720, alignSelf: 'center' },
  label: { color: '#94a3b8', fontSize: 14, marginTop: 8 },
  field: {
    backgroundColor: '#111a2e',
    color: '#e2e8f0',
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#1e293b',
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 16,
  },
  list: { padding: 16, gap: 10, width: '100%', maxWidth: 720, alignSelf: 'center' },
  empty: { color: '#64748b', textAlign: 'center', marginTop: 40, fontSize: 16 },
  bubble: { borderRadius: 14, padding: 12, maxWidth: '85%' },
  user: { backgroundColor: '#1d4ed8', alignSelf: 'flex-end' },
  bot: { backgroundColor: '#1e293b', alignSelf: 'flex-start' },
  bubbleText: { color: '#f1f5f9', fontSize: 16, lineHeight: 22 },
  spinner: { marginVertical: 8 },
  error: { color: '#fca5a5', paddingHorizontal: 16, paddingBottom: 6, textAlign: 'center' },
  inputRow: {
    flexDirection: 'row',
    gap: 8,
    padding: 12,
    width: '100%',
    maxWidth: 720,
    alignSelf: 'center',
  },
  sendBtn: {
    backgroundColor: '#0284c7',
    borderRadius: 10,
    paddingHorizontal: 18,
    justifyContent: 'center',
    alignItems: 'center',
    minHeight: 44,
  },
  disabled: { opacity: 0.5 },
  sendText: { color: '#fff', fontSize: 16, fontWeight: '600' },
});
