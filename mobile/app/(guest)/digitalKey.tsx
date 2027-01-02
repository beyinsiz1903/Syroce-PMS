import React, { useEffect, useMemo, useRef } from 'react';
import { ActivityIndicator, ScrollView, View } from 'react-native';
import { useLocalSearchParams } from 'expo-router';
import { useQuery } from '@tanstack/react-query';
import * as Brightness from 'expo-brightness';
import { useKeepAwakeSafe } from '../../src/hooks/useKeepAwakeSafe';
import QRCode from 'react-native-qrcode-svg';
import { Body, Card, EmptyState, H1, H2, Muted, webCenter } from '../../src/components/ui';
import { spacing, useTheme } from '../../src/theme';
import { tr } from '../../src/i18n/tr';
import { getDigitalKey, getGuestBookings, GuestBooking } from '../../src/api/guestBookings';
import { formatDate, formatTime } from '../../src/utils/format';

/**
 * Misafir Dijital Anahtar / QR ekranı (V3).
 *
 * V3 acceptance: "Resepsiyon kapısı + oda kapısı QR" — TWO scoped QR
 * codes shown on the same screen so the same booking grants:
 *   1. resepsiyon (lobi) erişimi — varışta self-service kiosk.
 *   2. oda kapısı erişimi — odada okuyucuda.
 *
 * Implementation notes:
 *   - Resepsiyon QR'i rezervasyon belirtecini taşır. Oda kapısı QR'i ise
 *     `/guest/digital-key` uç noktasından gelir: otel, anahtarı yalnız
 *     resepsiyon girişinden sonra verir, çıkışta iptal eder.
 *   - Ekran ön plandayken parlaklık %100'e çıkar. Bunun amacı QR'in kapı
 *     tarayıcısı tarafından temiz okunabilmesi. Çıkışta orijinal parlaklığa
 *     dönülür.
 *   - useKeepAwake() ekranın uyumasını engeller — kullanıcı QR'i göstermek
 *     için biraz beklerse ekran kilitlenmesin.
 */
export default function GuestDigitalKey() {
  const c = useTheme();
  useKeepAwakeSafe();
  const { id } = useLocalSearchParams<{ id?: string }>();
  // V3 (round 7): track previous brightness via a ref instead of state.
  // The cleanup callback in our mount-only `useEffect([])` would otherwise
  // close over the *initial* `null` value and never restore the user's
  // brightness on unmount — leaving the device stuck at 100%.
  const previousBrightnessRef = useRef<number | null>(null);

  const q = useQuery({ queryKey: ['guest-bookings'], queryFn: getGuestBookings });

  const booking: GuestBooking | null = useMemo(() => {
    const all = [...(q.data?.active_bookings || []), ...(q.data?.past_bookings || [])];
    if (id) return all.find((b) => b.id === id) || null;
    return q.data?.active_bookings?.[0] || null;
  }, [q.data, id]);

  // The hotel issues the door key only after check-in and retires it at
  // check-out; the app never makes one up from the booking.
  const keyQuery = useQuery({
    queryKey: ['guest-digital-key', booking?.id],
    queryFn: () => getDigitalKey(booking!.id),
    enabled: !!booking,
    retry: false,
  });

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const perms = await Brightness.requestPermissionsAsync();
        if (!perms.granted) return;
        const current = await Brightness.getBrightnessAsync();
        if (cancelled) return;
        previousBrightnessRef.current = current;
        await Brightness.setBrightnessAsync(1);
      } catch {
        // Brightness API not supported on this platform — ignore.
      }
    })();
    return () => {
      cancelled = true;
      const prev = previousBrightnessRef.current;
      if (prev != null) {
        // Fire-and-forget; we cannot await inside a cleanup function.
        Brightness.setBrightnessAsync(prev).catch(() => {
          // best-effort
        });
      }
    };
  }, []);

  // Build a scope-scoped QR payload. We always wrap into a JSON envelope
  // so kapı tarayıcısı `scope` alanını okuyup doğru kapıyı açabilsin.
  // When the backend has issued a signed token we embed it as `token`;
  // legacy bookings without a token fall back to the booking id +
  // confirmation pair (the kiosk still validates server-side).
  function buildReceptionPayload(): string {
    if (!booking) return '';
    const base: Record<string, unknown> = {
      v: 1,
      scope: 'reception',
      booking_id: booking.id,
      confirmation: booking.confirmation_number,
    };
    if (booking.qr_code_data) base.token = String(booking.qr_code_data);
    if (booking.room?.room_number) base.room = booking.room.room_number;
    return JSON.stringify(base);
  }

  const receptionPayload = useMemo(() => buildReceptionPayload(), [booking]);
  const roomPayload = keyQuery.isSuccess && keyQuery.data ? JSON.stringify(keyQuery.data) : '';

  if (q.isLoading) {
    return (
      <View
        style={{
          flex: 1,
          backgroundColor: c.bg,
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        <ActivityIndicator color={c.primary} />
      </View>
    );
  }

  if (!booking) {
    return (
      <View testID="smoke-digital-key" style={{ flex: 1, backgroundColor: c.bg }}>
        <EmptyState
          icon="key-outline"
          title={tr.guest.digitalKeyNoBookingTitle}
          message={tr.guest.digitalKeyNoBooking}
        />
      </View>
    );
  }

  return (
    <ScrollView
      testID="smoke-digital-key"
      contentContainerStyle={[
        {
          padding: spacing.lg,
          gap: spacing.lg,
          backgroundColor: c.bg,
          alignItems: 'center',
        },
        webCenter,
      ]}
    >
      <View style={{ alignSelf: 'stretch' }}>
        <H1>{tr.guest.digitalKeyTitle}</H1>
        <Muted>{tr.guest.digitalKeyHint}</Muted>
      </View>

      {/* Reception QR — works as soon as the booking is confirmed. */}
      <Card
        style={{
          alignItems: 'center',
          gap: spacing.md,
          padding: spacing.lg,
          alignSelf: 'stretch',
        }}
      >
        <H2>{tr.guest.digitalKeyReceptionTitle}</H2>
        <Muted style={{ textAlign: 'center' }}>{tr.guest.digitalKeyReceptionHint}</Muted>
        {receptionPayload ? (
          <View style={{ backgroundColor: '#ffffff', padding: spacing.lg, borderRadius: 12 }}>
            <QRCode
              value={receptionPayload}
              size={220}
              ecl="H"
              backgroundColor="#ffffff"
              color="#000000"
            />
          </View>
        ) : (
          <Muted>{tr.guest.digitalKeyUnavailable}</Muted>
        )}
        <Body style={{ textAlign: 'center' }}>
          {tr.guest.confirmation}: {booking.confirmation_number || '—'}
        </Body>
      </Card>

      {/* Room QR — exists only between check-in and check-out. */}
      <Card
        style={{
          alignItems: 'center',
          gap: spacing.md,
          padding: spacing.lg,
          alignSelf: 'stretch',
        }}
      >
        <H2>{tr.guest.digitalKeyRoomTitle}</H2>
        <Muted style={{ textAlign: 'center' }}>{tr.guest.digitalKeyRoomHint}</Muted>
        {roomPayload ? (
          <View style={{ backgroundColor: '#ffffff', padding: spacing.lg, borderRadius: 12 }}>
            <QRCode
              value={roomPayload}
              size={220}
              ecl="H"
              backgroundColor="#ffffff"
              color="#000000"
            />
          </View>
        ) : (
          <Muted>{keyQuery.isLoading ? tr.app.loading : tr.guest.digitalKeyUnavailable}</Muted>
        )}
        <Body style={{ textAlign: 'center' }}>
          {booking.hotel?.property_name || ''} · Oda {booking.room?.room_number || 'TBA'}
        </Body>
        <Muted style={{ textAlign: 'center' }}>
          {formatDate(booking.check_in)} {formatTime(booking.check_in)} →{' '}
          {formatDate(booking.check_out)} {formatTime(booking.check_out)}
        </Muted>
      </Card>

      <Card style={{ alignSelf: 'stretch' }}>
        <H2>{tr.guest.digitalKeyHowTo}</H2>
        <Body style={{ marginTop: spacing.xs }}>{tr.guest.digitalKeyStep1}</Body>
        <Body>{tr.guest.digitalKeyStep2}</Body>
        <Body>{tr.guest.digitalKeyStep3}</Body>
      </Card>
    </ScrollView>
  );
}
