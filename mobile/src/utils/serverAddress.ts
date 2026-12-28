// The hotel's own PMS address, chosen on the login screen.
//
// Each hotel runs Syroce on its own server, so a release build cannot know the
// address in advance. Only an https origin is accepted: the app's session
// cookies and tokens must not travel in clear text. A hotel-internal address
// works once the phone trusts the hotel's local certificate (see the on-prem
// README), or through the hotel's tunnel address.

export const SERVER_ADDRESS_KEY = 'syroce.server.url';

export class ServerAddressError extends Error {}

export function normalizeServerAddress(input: string): string {
  const raw = String(input ?? '').trim();
  if (!raw) throw new ServerAddressError('Sunucu adresini yazın.');
  const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(raw) ? raw : `https://${raw}`;
  let url: URL;
  try {
    url = new URL(withScheme);
  } catch {
    throw new ServerAddressError('Sunucu adresi geçerli değil.');
  }
  if (url.protocol !== 'https:') throw new ServerAddressError('Sunucu adresi https ile başlamalı.');
  if (url.username || url.password) throw new ServerAddressError('Adreste kullanıcı adı veya şifre olmamalı.');
  if (url.search || url.hash || (url.pathname && url.pathname !== '/')) {
    throw new ServerAddressError('Yalnız sunucu adresini yazın, sayfa yolu eklemeyin.');
  }
  if (!url.hostname || url.hostname.endsWith('.')) throw new ServerAddressError('Sunucu adresi geçerli değil.');
  return url.origin;
}
