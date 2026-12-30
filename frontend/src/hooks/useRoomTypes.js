import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';

/** Otelin kendi oda kayıtlarındaki oda tipleri; sabit bir liste varsayılmaz. */
export const useRoomTypes = () => {
  const [state, setState] = useState({ roomTypes: [], loading: true, error: false });

  const reload = useCallback(async () => {
    setState(previous => ({ ...previous, loading: true, error: false }));
    try {
      const { data } = await axios.get('/pms/rooms');
      const rooms = Array.isArray(data) ? data : data?.rooms || [];
      const roomTypes = [...new Set(rooms.map(room => room.room_type).filter(Boolean))]
        .sort((left, right) => left.localeCompare(right, 'tr'));
      setState({ roomTypes, loading: false, error: false });
    } catch {
      setState({ roomTypes: [], loading: false, error: true });
    }
  }, []);

  useEffect(() => { reload(); }, [reload]);

  return { ...state, reload };
};
