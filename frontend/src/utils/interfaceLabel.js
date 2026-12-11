import i18n from 'i18next';

export function interfaceLabel(key, defaultValue) {
  return i18n.t(key, { defaultValue }) ?? defaultValue;
}
