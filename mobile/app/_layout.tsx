import React, { useEffect, useMemo } from 'react';
import { ActivityIndicator, AppState, Pressable, Text, View } from 'react-native';
import { Stack, useRootNavigationState, useRouter, useSegments } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { GestureHandlerRootView } from 'react-native-gesture-handler';
import { onlineManager, QueryClientProvider } from '@tanstack/react-query';
import NetInfo from '@react-native-community/netinfo';
import { useAuthStore } from '../src/state/authStore';
import { useSettingsStore } from '../src/state/settingsStore';
import { useTheme, useResolvedScheme } from '../src/theme';
import {
  GROUP_SEGMENTS,
  ROUTES,
} from '../src/navigation/routes';
import { mobileHome } from '../src/navigation/routeAccess';
import { setupOfflineCache } from '../src/cache/persister';
import { markSync } from '../src/cache/offlineMeta';
import { flushPosQueue, refreshPosQueueCount, type QueueScope } from '../src/cache/posQueue';
import { BiometricLockGate } from '../src/components/BiometricLockGate';
import { installCertPinning } from '../src/security/certPinning';
import { queryClient } from '../src/cache/queryClient';
import { captureNativeError, installNativeErrorTracking, setNativeErrorRoute } from '../src/observability/nativeErrors';
import { attachPushListeners, registerForPush, resetPushStatus } from '../src/notifications/push';

// V3: install the pinned-fetch wrapper before anything else — this swaps
// `globalThis.fetch` so subsequent API calls in client.ts route through
// the SSL-pinning library on production builds. No-op on Expo Go.
installCertPinning();

// Mark a successful sync timestamp whenever a query succeeds so the
// OfflineBanner can show "Son güncelleme X dk önce" once we drop offline.
queryClient.getQueryCache().subscribe((event) => {
  if (event.type === 'updated' && event.action.type === 'success') {
    markSync();
  }
});

const FOREGROUND_REPORT_QUERIES = new Set([
  'gm-snapshot', 'hub-today', 'acc-financial-summary', 'mobile-daily-flash',
  'report-finance-snapshot', 'report-company-aging', 'report-market-segment',
  'report-control-catalogue', 'report-control',
]);

function AuthGate({ children }: { children: React.ReactNode }) {
  const segments = useSegments();
  const router = useRouter();
  const rootNavigationState = useRootNavigationState();
  const { user, loading, hydrate } = useAuthStore();
  const hydrateSettings = useSettingsStore((s) => s.hydrate);
  useEffect(() => { setNativeErrorRoute(`/${segments.join('/')}`); }, [segments]);

  useEffect(() => {
    const tenantId = user?.tenant_id || user?.hotel_id;
    const userId = user?.id || user?.user_id;
    if (!tenantId || !userId) return;
    const scope: QueueScope = { tenantId, userId };
    refreshPosQueueCount(scope).catch(() => {});
    flushPosQueue(scope).catch(() => {});
  }, [user?.tenant_id, user?.hotel_id, user?.id, user?.user_id]);

  useEffect(() => {
    hydrate();
    hydrateSettings();
  }, [hydrate, hydrateSettings]);

  useEffect(() => {
    let previous = AppState.currentState;
    const sub = AppState.addEventListener('change', state => {
      const resumed = state === 'active' && previous !== 'active';
      previous = state;
      const auth = useAuthStore.getState();
      if (resumed && auth.user && !auth.loading) {
        void auth.hydrate().then(() => {
          const current = useAuthStore.getState();
          if (!current.user || current.loading || AppState.currentState !== 'active') return;
          return queryClient.invalidateQueries({
            predicate: query => typeof query.queryKey[0] === 'string' && FOREGROUND_REPORT_QUERIES.has(query.queryKey[0]),
            refetchType: 'active',
          });
        }).catch(() => { /* The auth and report queries own their error states. */ });
      }
    });
    return () => sub.remove();
  }, []);

  useEffect(() => {
    if (!user) useSettingsStore.setState({ biometricLock: false });
  }, [user]);

  useEffect(() => {
    resetPushStatus();
    // Only reuse permission already granted to this installation. The profile
    // has an explicit opt-in action; routine login never opens an OS prompt.
    if (user) void registerForPush({ requestPermission: false });
  }, [user?.id, user?.user_id, user?.tenant_id, user?.hotel_id]);

  useEffect(() => {
    if (!user || loading || !rootNavigationState?.key) return;
    return attachPushListeners(router, user);
  }, [user, loading, router, rootNavigationState?.key]);

  useEffect(() => {
    // Login/hydration can finish before Expo Router has mounted the root
    // navigator on a cold iOS launch. Navigating in that small window throws
    // and leaves the otherwise-valid session on the generic error screen.
    // Wait for the navigator key before applying the auth redirect.
    if (loading || !rootNavigationState?.key) return;
    const first = segments[0];
    const inAuth = first === '(auth)';

    if (!user) {
      if (!inAuth) router.replace(ROUTES.login);
      return;
    }

    // Each group prevents unauthorized children from mounting. The root
    // navigator must remain mounted while hydration/redirects complete.
    if (inAuth || !GROUP_SEGMENTS.includes(first as (typeof GROUP_SEGMENTS)[number])) {
      router.replace(mobileHome(user));
    }
  }, [user, loading, rootNavigationState?.key, segments, router]);

  return <>{children}</>;
}

function RootShell() {
  const c = useTheme();
  const scheme = useResolvedScheme();
  return (
    <View style={{ flex: 1, backgroundColor: c.bg }}>
      <StatusBar style={scheme === 'dark' ? 'light' : 'dark'} />
      <Stack
        screenOptions={{
          headerStyle: { backgroundColor: c.surface },
          headerTitleStyle: { color: c.text },
          headerTintColor: c.text,
          contentStyle: { backgroundColor: c.bg },
        }}
      >
        <Stack.Screen name="(auth)" options={{ headerShown: false }} />
        <Stack.Screen name="(home)" options={{ headerShown: false }} />
        <Stack.Screen name="(frontdesk)" options={{ headerShown: false }} />
        <Stack.Screen name="(housekeeping)" options={{ headerShown: false }} />
        <Stack.Screen name="(gm)" options={{ headerShown: false }} />
        <Stack.Screen name="(guest)" options={{ headerShown: false }} />
        <Stack.Screen name="(departments)" options={{ headerShown: false }} />
        <Stack.Screen name="index" options={{ headerShown: false }} />
      </Stack>
    </View>
  );
}

export default function RootLayout() {
  const locale = useSettingsStore((s) => s.locale);
  // Wire up the offline-cache persister exactly once. The dispose function
  // is captured so HMR updates can release listeners cleanly during dev.
  useEffect(() => {
    installNativeErrorTracking();
    const dispose = setupOfflineCache(queryClient);
    // V3 (round 7): drive React Query's onlineManager from NetInfo so
    // queued mutations + `refetchOnReconnect` fire correctly when we
    // come back online. Earlier rounds wired NetInfo into focusManager,
    // which conflated "user is looking" with "we have a network" and
    // produced the wrong refetch semantics (e.g. paused queries on
    // background, refetched on reconnect even when the screen wasn't
    // visible). onlineManager is the canonical hook for connectivity.
    const netSub = NetInfo.addEventListener((state) => {
      const online = !!state.isConnected;
      onlineManager.setOnline(online);
      // Drain the durable POS write queue the moment we come back online so
      // orders entered offline are sent (server-authoritative, exactly once).
      if (online) {
        const user = useAuthStore.getState().user;
        const tenantId = user?.tenant_id || user?.hotel_id;
        const userId = user?.id || user?.user_id;
        if (tenantId && userId) flushPosQueue({ tenantId, userId }).catch(() => {});
      }
    });
    return () => {
      dispose();
      netSub();
    };
  }, []);

  // Memoise so React doesn't recreate the providers on every render.
  const tree = useMemo(
    () => (
      <GestureHandlerRootView style={{ flex: 1 }}>
        <SafeAreaProvider>
          <QueryClientProvider client={queryClient}>
            <BiometricLockGate>
              <AuthGate>
                <RootShell />
              </AuthGate>
            </BiometricLockGate>
          </QueryClientProvider>
        </SafeAreaProvider>
      </GestureHandlerRootView>
    ),
    [locale],
  );

  return tree;
}

// A screen-level render exception must never look like a native application
// crash to an operator. Expo Router shows this fallback for a broken route and
// keeps the session alive so the operator can retry or navigate back after a
// future diagnostic update.
export function ErrorBoundary({
  error,
  retry,
}: {
  error: Error;
  retry: () => void;
}) {
  // Keep diagnostics in device logs. Operators should see a calm recovery
  // action, never implementation details or a stack trace.
  console.error('[mobile] route render failed', error);
  captureNativeError(error, 'render');
  return (
    <View
      style={{ flex: 1, alignItems: 'center', justifyContent: 'center', padding: 24, gap: 16 }}
    >
      <Text style={{ fontSize: 20, fontWeight: '700' }}>Ekran açılamadı</Text>
      <Text style={{ textAlign: 'center', color: '#64748b' }}>
        Uygulama oturumunuz açık kaldı. Tekrar deneyin; sorun sürerse destek ekibine bildirin.
      </Text>
      <Pressable
        onPress={retry}
        accessibilityRole="button"
        style={{ backgroundColor: '#2563eb', borderRadius: 10, paddingHorizontal: 18, paddingVertical: 12 }}
      >
        <Text style={{ color: '#fff', fontWeight: '700' }}>Tekrar dene</Text>
      </Pressable>
    </View>
  );
}

export function LoadingScreen() {
  const c = useTheme();
  return (
    <View
      style={{ flex: 1, alignItems: 'center', justifyContent: 'center', backgroundColor: c.bg }}
    >
      <ActivityIndicator color={c.primary} />
    </View>
  );
}
