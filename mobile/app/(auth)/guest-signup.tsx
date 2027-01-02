import React, { useState } from 'react';
import { KeyboardAvoidingView, Platform, ScrollView, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter } from 'expo-router';
import { Body, Button, Card, Field, H1, Muted, webCenter } from '../../src/components/ui';
import { confirmGuestSignUp, requestGuestSignUp } from '../../src/api/auth';
import { useAuthStore } from '../../src/state/authStore';
import { spacing, useTheme } from '../../src/theme';
import { userSafeErrorMessage } from '../../src/utils/userSafeErrorMessage';

/** Guests prove the e-mail address on their booking, then see their stays. */
export default function GuestSignUpScreen() {
  const c = useTheme();
  const router = useRouter();
  const login = useAuthStore((state) => state.login);
  const [form, setForm] = useState({ name: '', email: '', phone: '', password: '' });
  const [code, setCode] = useState('');
  const [codeSent, setCodeSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const set = (key: keyof typeof form) => (value: string) => setForm((current) => ({ ...current, [key]: value }));

  const run = async (step: () => Promise<void>, fallback: string) => {
    setBusy(true);
    setError('');
    try {
      await step();
    } catch (err) {
      setError(userSafeErrorMessage(err instanceof Error ? err.message : undefined, fallback));
    } finally {
      setBusy(false);
    }
  };
  const sendCode = () => run(async () => {
    await requestGuestSignUp(form);
    setCodeSent(true);
  }, 'Kod gönderilemedi. Birkaç dakika sonra tekrar deneyin.');
  const confirm = () => run(async () => {
    await confirmGuestSignUp(form.email, code);
    await login(form.email.trim().toLowerCase(), form.password);
  }, 'Kod doğrulanamadı. Kodu kontrol edip tekrar deneyin.');

  const ready = form.name.trim().length > 1 && /\S+@\S+\.\S+/.test(form.email) && form.password.length >= 8;

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: c.bg }}>
      <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined} style={{ flex: 1 }}>
        <ScrollView
          contentContainerStyle={[{ flexGrow: 1, justifyContent: 'center', padding: spacing.xl }, webCenter]}
          keyboardShouldPersistTaps="handled"
        >
          <View style={{ gap: spacing.lg }}>
            <H1>Misafir kaydı</H1>
            <Card style={{ gap: spacing.md }}>
              {codeSent ? (
                <>
                  <Muted>{`${form.email.trim()} adresine gönderdiğimiz 6 haneli kodu yazın. Kod 15 dakika geçerlidir. Gelmediyse gereksiz (spam) klasörüne de bakın.`}</Muted>
                  <Field label="Doğrulama kodu" keyboardType="number-pad" maxLength={6} value={code} onChangeText={setCode} textContentType="oneTimeCode" testID="guest-signup-code" />
                  <Button title="Doğrula ve giriş yap" loading={busy} disabled={code.trim().length !== 6} onPress={confirm} testID="guest-signup-confirm" fullWidth />
                  <Button title="Bilgileri düzelt" variant="secondary" onPress={() => { setCodeSent(false); setCode(''); setError(''); }} fullWidth />
                </>
              ) : (
                <>
                  <Muted>Rezervasyonunuzda kullandığınız e-posta adresiyle kaydolun.</Muted>
                  <Field label="Ad soyad" value={form.name} onChangeText={set('name')} textContentType="name" testID="guest-signup-name" />
                  <Field label="E-posta" keyboardType="email-address" autoCapitalize="none" autoCorrect={false} value={form.email} onChangeText={set('email')} textContentType="emailAddress" testID="guest-signup-email" />
                  <Field label="Telefon (isteğe bağlı)" keyboardType="phone-pad" value={form.phone} onChangeText={set('phone')} textContentType="telephoneNumber" />
                  <Field label="Şifre (en az 8 karakter)" secureTextEntry value={form.password} onChangeText={set('password')} textContentType="newPassword" testID="guest-signup-password" />
                  <Button title="Doğrulama kodu gönder" loading={busy} disabled={!ready} onPress={sendCode} testID="guest-signup-send" fullWidth />
                </>
              )}
              {error ? <Body style={{ color: c.danger }} accessibilityLiveRegion="polite">{error}</Body> : null}
              <Button title="Girişe dön" variant="secondary" onPress={() => router.replace('/(auth)/login')} fullWidth />
            </Card>
          </View>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}
