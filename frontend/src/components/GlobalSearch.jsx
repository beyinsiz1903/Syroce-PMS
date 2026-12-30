import { formatCalendarDay } from '@/lib/displayDate';
import { interfaceLabel } from '@/utils/interfaceLabel';
import React, { useState, useEffect, useMemo } from 'react';
import axios from 'axios';
import { Search, User, Calendar, Home, X, FileText } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Input } from '@/components/ui/input';
import { Card, CardContent } from '@/components/ui/card';
import { NAV_ITEMS } from '@/config/navItems';
import { canAccessNavItem, canAccessPmsTab } from '@/utils/moduleAccess';
import { useEntitlements } from '@/context/EntitlementContext';

const trLower = (s) => (s || '').toLocaleLowerCase('tr');

export const normalizeSearchResults = (data, collectionKey) => {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data[collectionKey])) return data[collectionKey];
  return [];
};

const GlobalSearch = ({ onSelectResult, user }) => {
  const { hasModule } = useEntitlements();
  const { t } = useTranslation();
  const [query, setQuery] = useState('');
  const [results, setResults] = useState({ guests: [], bookings: [], rooms: [] });
  const [isOpen, setIsOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const canSearchGuests = canAccessPmsTab(user, 'guests');
  const canSearchBookings = canAccessPmsTab(user, 'bookings');
  const canSearchRooms = canAccessPmsTab(user, 'rooms');
  const hasRecordSearch = canSearchGuests || canSearchBookings || canSearchRooms;

  const searchablePages = useMemo(
    () =>
      (NAV_ITEMS || [])
        .filter((item) => item && item.path && item.label && canAccessNavItem(user, item)
          && (!item.moduleKey || hasModule(item.moduleKey)))
        .map((item) => ({
          key: item.key,
          path: item.path,
          label: t(`navKeys.${item.key}`, item.label),
          rawLabel: item.label,
        })),
    [t, user, hasModule]
  );

  const pageMatches = useMemo(() => {
    if (!query || query.length < 2) return [];
    const needle = trLower(query);
    return searchablePages
      .filter(
        (p) =>
          trLower(p.label).includes(needle) ||
          trLower(p.rawLabel).includes(needle) ||
          trLower(p.key).includes(needle)
      )
      .slice(0, 5);
  }, [query, searchablePages]);

  useEffect(() => {
    let current = true;
    setLoading(false);
    if (query.length < 2) {
      setResults({ guests: [], bookings: [], rooms: [] });
      return;
    }

    // Clear stale remote results immediately so a new query never shows
    // entities matched by the previous query while the fetch is in flight.
    setResults({ guests: [], bookings: [], rooms: [] });

    const searchTimeout = setTimeout(async () => {
      setLoading(true);
      try {
        const [guestsRes, bookingsRes, roomsRes] = await Promise.all([
          canSearchGuests ? axios.get(`/pms/guests/search?q=${encodeURIComponent(query)}&limit=3`).catch(() => ({ data: [] })) : { data: [] },
          canSearchBookings ? axios.get(`/pms/bookings?search=${encodeURIComponent(query)}&limit=3`).catch(() => ({ data: [] })) : { data: [] },
          canSearchRooms ? axios.get(`/pms/rooms?search=${encodeURIComponent(query)}&limit=3`).catch(() => ({ data: [] })) : { data: [] }
        ]);

        if (!current) return;
        setResults({
          guests: normalizeSearchResults(guestsRes.data, 'guests').slice(0, 3),
          bookings: normalizeSearchResults(bookingsRes.data, 'bookings').slice(0, 3),
          rooms: normalizeSearchResults(roomsRes.data, 'rooms').slice(0, 3)
        });
      } catch {
        if (current) setResults({ guests: [], bookings: [], rooms: [] });
      } finally {
        if (current) setLoading(false);
      }
    }, 300);

    return () => { current = false; clearTimeout(searchTimeout); };
  }, [query, user, canSearchGuests, canSearchBookings, canSearchRooms]);

  const totalResults =
    results.guests.length + results.bookings.length + results.rooms.length + pageMatches.length;

  return (
    <div className="relative">
      <div className="relative">
        <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 text-gray-400 w-4 h-4" />
        <Input
          type="text"
          placeholder={hasRecordSearch
            ? t('globalSearch.placeholder', 'Misafir, rezervasyon, oda, sayfa ara...')
            : t('globalSearch.pagePlaceholder', 'Sayfa ara...')}
          className="pl-10 pr-10"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setIsOpen(true);
          }}
          onFocus={() => setIsOpen(true)}
        />
        {query && (
          <button
            className="absolute right-3 top-1/2 transform -translate-y-1/2 text-gray-400 hover:text-gray-600"
            onClick={() => {
              setQuery('');
              setResults({ guests: [], bookings: [], rooms: [] });
              setIsOpen(false);
            }}
          >
            <X className="w-4 h-4" />
          </button>
        )}
      </div>

      {isOpen && query.length >= 2 && (
        <Card className="absolute z-50 w-full mt-2 max-h-96 overflow-y-auto shadow-lg">
          <CardContent className="p-2">
            {loading && totalResults === 0 ? (
              <div className="text-center py-4 text-gray-500">
                {t('globalSearch.searching', 'Aranıyor...')}
              </div>
            ) : totalResults === 0 ? (
              <div className="text-center py-4 text-gray-500">
                {t('globalSearch.noResults', 'Sonuç bulunamadı')}
              </div>
            ) : (
              <div className="space-y-2">
                {/* Pages */}
                {pageMatches.length > 0 && (
                  <div>
                    <div className="text-xs font-semibold text-gray-500 px-2 py-1">
                      {t('globalSearch.pages', 'SAYFALAR')}
                    </div>
                    {pageMatches.map((page) => (
                      <button
                        key={page.key}
                        className="w-full text-left px-3 py-2 hover:bg-gray-100 rounded flex items-center gap-2"
                        onClick={() => {
                          onSelectResult?.({ type: 'page', data: page });
                          setIsOpen(false);
                          setQuery('');
                        }}
                      >
                        <FileText className="w-4 h-4 text-amber-500" />
                        <div>
                          <div className="font-medium">{page.label}</div>
                          <div className="text-xs text-gray-500">{page.path}</div>
                        </div>
                      </button>
                    ))}
                  </div>
                )}

                {/* Guests */}
                {results.guests.length > 0 && (
                  <div>
                    <div className="text-xs font-semibold text-gray-500 px-2 py-1">
                      {t('globalSearch.guests', 'MİSAFİRLER')}
                    </div>
                    {results.guests.map((guest) => (
                      <button
                        key={guest.id}
                        className="w-full text-left px-3 py-2 hover:bg-gray-100 rounded flex items-center gap-2"
                        onClick={() => {
                          onSelectResult?.({ type: 'guest', data: guest });
                          setIsOpen(false);
                          setQuery('');
                        }}
                      >
                        <User className="w-4 h-4 text-blue-500" />
                        <div>
                          <div className="font-medium">{guest.name}</div>
                          <div className="text-xs text-gray-500">{guest.email || guest.phone}</div>
                        </div>
                      </button>
                    ))}
                  </div>
                )}

                {/* Bookings */}
                {results.bookings.length > 0 && (
                  <div>
                    <div className="text-xs font-semibold text-gray-500 px-2 py-1">
                      {t('globalSearch.bookings', 'REZERVASYONLAR')}
                    </div>
                    {results.bookings.map((booking) => (
                      <button
                        key={booking.id}
                        className="w-full text-left px-3 py-2 hover:bg-gray-100 rounded flex items-center gap-2"
                        onClick={() => {
                          onSelectResult?.({ type: 'booking', data: booking });
                          setIsOpen(false);
                          setQuery('');
                        }}
                      >
                        <Calendar className="w-4 h-4 text-green-500" />
                        <div>
                          <div className="font-medium">Booking #{String(booking.id).slice(0, 8)}</div>
                          <div className="text-xs text-gray-500">
                            {booking.check_in ? formatCalendarDay(booking.check_in) : ''}
                            {booking.check_out ? ` - ${formatCalendarDay(booking.check_out)}` : ''}
                          </div>
                        </div>
                      </button>
                    ))}
                  </div>
                )}

                {/* Rooms */}
                {results.rooms.length > 0 && (
                  <div>
                    <div className="text-xs font-semibold text-gray-500 px-2 py-1">
                      {t('globalSearch.rooms', 'ODALAR')}
                    </div>
                    {results.rooms.map((room) => (
                      <button
                        key={room.id}
                        className="w-full text-left px-3 py-2 hover:bg-gray-100 rounded flex items-center gap-2"
                        onClick={() => {
                          onSelectResult?.({ type: 'room', data: room });
                          setIsOpen(false);
                          setQuery('');
                        }}
                      >
                        <Home className="w-4 h-4 text-indigo-500" />
                        <div>
                          <div className="font-medium">{interfaceLabel("experience.room", "Room")} {room.room_number}</div>
                          <div className="text-xs text-gray-500 capitalize">{room.room_type} - {room.status}</div>
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
};

export default GlobalSearch;
