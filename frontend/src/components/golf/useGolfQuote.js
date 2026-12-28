import { useEffect, useState } from 'react';
import axios from 'axios';

// Server price for a tee time. Price rules (weekday, hour, season) live on the
// server, so the booking form shows and sends the same fee the booking will use.
export default function useGolfQuote({ courseId, teeTime, partySize, cartCount, playerIds, fallback }) {
  const [quote, setQuote] = useState(null);
  const ids = (playerIds || []).filter(Boolean).join(',');
  useEffect(() => {
    if (!courseId || !teeTime) { setQuote(null); return undefined; }
    let live = true;
    const params = new URLSearchParams({ course_id: courseId, tee_time: teeTime, party_size: String(partySize || 1), cart_count: String(cartCount || 0) });
    ids.split(',').filter(Boolean).forEach((id) => params.append('player_ids', id));
    const timer = setTimeout(() => {
      axios.get(`/golf/price-quote?${params.toString()}`)
        .then(({ data }) => { if (live) setQuote(data); })
        .catch(() => { if (live) setQuote(null); });
    }, 200);
    return () => { live = false; clearTimeout(timer); };
  }, [courseId, teeTime, partySize, cartCount, ids]);
  return { price: quote ? quote.price : fallback, rule: quote?.price_rule || null, fromServer: Boolean(quote) };
}
