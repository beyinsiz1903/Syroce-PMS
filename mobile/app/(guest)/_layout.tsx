import React from 'react';
import { MobileRouteGate } from '../../src/components/MobileRouteGate';
import { Ionicons } from '@expo/vector-icons';
import { Tabs } from 'expo-router';
import type { ColorValue } from 'react-native';
import { useTheme } from '../../src/theme';
import { tr } from '../../src/i18n/tr';
import { HeaderBackButton } from '../../src/components/HeaderBackButton';
import { ROUTES } from '../../src/navigation/routes';

// `href:null` ekranlar Tabs altinda router.push ile acilir; Tabs header'i geri
// oku cizmez, bu yuzden detay sayfalari icin headerLeft'e ozel geri butonu
// takiyoruz (gecmis yoksa guest ana ekranina doner).
const backOptions = { headerLeft: () => <HeaderBackButton fallback={ROUTES.guest} /> };

type IoniconName = keyof typeof Ionicons.glyphMap;

function tabIcon(active: IoniconName, inactive: IoniconName) {
  return ({ color, focused, size }: { color: ColorValue; focused: boolean; size: number }) => (
    <Ionicons name={focused ? active : inactive} size={size ?? 24} color={color} />
  );
}

export default function GuestLayout() {
  return <MobileRouteGate><GuestLayoutContent /></MobileRouteGate>;
}

function GuestLayoutContent() {
  const c = useTheme();
  return (
    <Tabs
      screenOptions={{
        tabBarStyle: { backgroundColor: c.surface, borderTopColor: c.border },
        tabBarActiveTintColor: c.primary,
        tabBarInactiveTintColor: c.textMuted,
        tabBarLabelStyle: { fontSize: 10 },
        headerStyle: { backgroundColor: c.surface },
        headerTitleStyle: { color: c.text },
        headerTintColor: c.text,
      }}
    >
      <Tabs.Screen name="index" options={{ title: tr.tabs.bookings, tabBarIcon: tabIcon('bed', 'bed-outline') }} />
      <Tabs.Screen name="checkin" options={{ title: tr.tabs.onlineCheckin, tabBarIcon: tabIcon('create', 'create-outline') }} />
      <Tabs.Screen name="roomservice" options={{ title: tr.tabs.roomService, tabBarIcon: tabIcon('restaurant', 'restaurant-outline') }} />
      <Tabs.Screen name="messages" options={{ title: tr.tabs.messages, tabBarIcon: tabIcon('chatbubbles', 'chatbubbles-outline') }} />
      <Tabs.Screen name="loyalty" options={{ title: tr.tabs.loyalty, tabBarIcon: tabIcon('ribbon', 'ribbon-outline') }} />
      <Tabs.Screen name="qrBadge" options={{ title: tr.tabs.qrBadge, tabBarIcon: tabIcon('qr-code', 'qr-code-outline') }} />
      <Tabs.Screen name="more" options={{ href: null, title: tr.more.profile, ...backOptions }} />
      <Tabs.Screen
        name="booking"
        options={{ href: null, title: tr.guest.bookingDetail, ...backOptions }}
      />
      <Tabs.Screen name="cart" options={{ href: null, title: tr.guest.cart, ...backOptions }} />
      <Tabs.Screen
        name="orders"
        options={{ href: null, title: tr.guest.orderHistory, ...backOptions }}
      />
      <Tabs.Screen
        name="earlylate"
        options={{ href: null, title: tr.guest.earlyLateTitle, ...backOptions }}
      />
      <Tabs.Screen
        name="messageThread"
        options={{ href: null, title: tr.guest.messagesTitle, ...backOptions }}
      />
      <Tabs.Screen
        name="digitalKey"
        options={{ href: null, title: tr.guest.digitalKeyTitle, ...backOptions }}
      />
    </Tabs>
  );
}
