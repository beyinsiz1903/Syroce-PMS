import { errorMessage } from './errorMessage';

export default function apiErrorText(err, fallback = 'İşlem tamamlanamadı.') {
  const message = errorMessage(err?.response?.data?.detail);
  return typeof message === 'string' && message.trim() ? message : errorMessage(fallback);
}
