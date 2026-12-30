import { interfaceLabel } from '@/utils/interfaceLabel';
import React, { useState, useEffect } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Checkbox } from '@/components/ui/checkbox';
import { CheckCircle, MessageSquare, Sparkles, Zap, FileText } from 'lucide-react';
import RoomIssueDialog from '@/components/housekeeping/RoomIssueDialog';
import { useTranslation } from 'react-i18next';

export const getRoomHousekeepingStatus = (room) =>
  room?.housekeeping_status ?? room?.hk_status ?? 'clean';

const STATUS_LABELS = { dirty: 'Kirli', cleaning: 'Temizleniyor', clean: 'Temiz', inspected: 'Denetlendi', maintenance: 'Bakımda', out_of_order: 'Kullanım dışı' };
const EMPTY_LABELS = { dirty: 'Temizlenecek oda yok.', cleaning: 'Temizliği süren oda yok.', clean: 'Temiz oda yok.', inspected: 'Denetlenmiş oda yok.' };

const HousekeepingMobileApp = ({ user }) => {
  const { t } = useTranslation();
  const [rooms, setRooms] = useState([]);
  const [selectedRoom, setSelectedRoom] = useState(null);
  const [checklistItems, setChecklistItems] = useState([]);
  const [filter, setFilter] = useState('dirty'); // dirty, cleaning, clean, inspected
  const [issueOpen, setIssueOpen] = useState(false);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    loadRooms();
  // eslint-disable-next-line react-hooks/exhaustive-deps -- mevcut davranış korunuyor; toplu temizlik turunda eklendi, niyet inceleme bekliyor
  }, [filter]);

  const loadRooms = async () => {
    try {
      const response = await axios.get(`/pms/housekeeping/rooms`, { params: { status_filter: filter } });
      setRooms(response.data.rooms || response.data || []);
    } catch (error) {
      console.error('Failed to load rooms:', error);
    }
  };

  const handleStartCleaning = async (room) => {
    try {
      await axios.put(`/pms/housekeeping/rooms/${room.id || room._id}/status`, { status: 'cleaning' });
      setSelectedRoom(room);
      const checklistRes = await axios.get('/housekeeping/checklist');
      setChecklistItems(checklistRes.data.items || []);
      toast.success(`Oda ${room.room_number} temizliği başladı`);
    } catch (error) {
      toast.error('Temizlik başlatılamadı');
    }
  };

  const handleCompleteTask = async (roomId, itemId) => {
    const updatedChecklist = checklistItems.map(item =>
      item.id === itemId ? { ...item, completed: !item.completed } : item
    );
    setChecklistItems(updatedChecklist);
  };

  const handleFinishCleaning = async () => {
    if (!selectedRoom) return;

    setLoading(true);
    try {
      await axios.put(`/pms/housekeeping/rooms/${selectedRoom.id || selectedRoom._id}/status`, { status: 'inspected' });

      toast.success(`Oda ${selectedRoom.room_number} temizlendi ve denetlendi olarak işaretlendi`);
      setSelectedRoom(null);
      setChecklistItems([]);
      loadRooms();
    } catch (error) {
      toast.error('Temizlik tamamlanamadı');
    } finally {
      setLoading(false);
    }
  };

  const handleQuickStatusUpdate = async (roomId, roomNumber, newStatus) => {
    try {
      await axios.put(`/pms/housekeeping/rooms/${roomId}/status`, { status: newStatus });
      toast.success(`Oda ${roomNumber}: ${STATUS_LABELS[newStatus] || newStatus}`);
      loadRooms();
    } catch (error) {
      toast.error('Oda durumu güncellenemedi');
    }
  };

  const getRoomStatusBadge = (status) => {
    const colors = {
      dirty: 'bg-red-100 text-red-700',
      clean: 'bg-green-100 text-green-700',
      inspected: 'bg-blue-100 text-blue-700',
      occupied: 'bg-yellow-100 text-yellow-700'
    };
    return colors[status] || 'bg-gray-100 text-gray-700';
  };

  if (selectedRoom) {
    return (
      <div className="max-w-md mx-auto bg-background min-h-screen">
        {/* Header */}
        <div className="mobile-module-header p-4 sticky top-0 z-10">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h1 className="text-xl font-bold">{interfaceLabel("experience.room", "Room")} {selectedRoom.room_number}</h1>
              <p className="text-sm text-muted-foreground">{selectedRoom.room_type}</p>
            </div>
            <Badge className="bg-primary text-primary-foreground">Temizleniyor</Badge>
          </div>
        </div>

        {/* Checklist */}
        <div className="p-4 space-y-3">
          <Card>
            <CardHeader>
              <CardTitle className="text-lg">Temizlik kontrol listesi</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              {checklistItems.map((item) => (
                <div key={item.id} className="flex items-center gap-3 p-3 bg-gray-50 rounded">
                  <Checkbox
                    checked={item.completed}
                    onCheckedChange={() => handleCompleteTask(selectedRoom.id, item.id)}
                  />
                  <div className="flex-1">
                    <div className={item.completed ? 'line-through text-gray-500' : ''}>
                      {item.task}
                    </div>
                    {item.area && (
                      <div className="text-xs text-gray-500">{item.area}</div>
                    )}
                  </div>
                  {item.completed && <CheckCircle className="w-5 h-5 text-green-500" />}
                </div>
              ))}
            </CardContent>
          </Card>

          {/* Actions */}
          <div className="grid grid-cols-2 gap-3">
            <Button variant="outline" onClick={() => {
              setSelectedRoom(null);
              setChecklistItems([]);
              setFilter('cleaning');
              loadRooms();
            }}>
              Listeye dön
            </Button>
            <Button
              onClick={handleFinishCleaning}
              disabled={loading || !checklistItems.every(item => item.completed)}
              className="bg-green-600 hover:bg-green-700"
            >
              Temizliği bitir
            </Button>
          </div>

          {/* Quick Actions */}
          <Button variant="outline" className="w-full" onClick={() => setIssueOpen(true)}>
            <MessageSquare className="w-4 h-4 mr-2" />
            Arıza bildir
          </Button>
          <RoomIssueDialog open={issueOpen} onOpenChange={setIssueOpen} room={selectedRoom} />
        </div>
      </div>
    );
  }

  return (
    <div className="max-w-md mx-auto bg-background min-h-screen">
      {/* Header */}
      <div className="mobile-module-header p-4 sticky top-0 z-10">
        <h1 className="text-xl font-bold">{interfaceLabel("interfaceCopy.Housekeeping", "Housekeeping")}</h1>
        <p className="text-sm text-muted-foreground">{user?.name || 'Personel'}</p>
      </div>

      {/* Filter Tabs */}
      <div className="bg-white border-b p-2 sticky top-16 z-10">
        <div className="flex gap-2 overflow-x-auto">
          <button
            onClick={() => setFilter('dirty')}
            className={`px-4 py-2 rounded-full text-sm font-semibold ${
              filter === 'dirty' ? 'bg-red-600 text-white' : 'bg-gray-100 text-gray-600'
            }`}
          >
            Temizlenecek{filter === 'dirty' ? ` (${rooms.length})` : ''}
          </button>
          <button
            onClick={() => setFilter('cleaning')}
            className={`px-4 py-2 rounded-full text-sm font-semibold ${
              filter === 'cleaning' ? 'bg-amber-600 text-white' : 'bg-gray-100 text-gray-600'
            }`}
          >
            Temizleniyor
          </button>
          <button
            onClick={() => setFilter('clean')}
            className={`px-4 py-2 rounded-full text-sm font-semibold ${
              filter === 'clean' ? 'bg-green-600 text-white' : 'bg-gray-100 text-gray-600'
            }`}
          >
            Temiz
          </button>
          <button
            onClick={() => setFilter('inspected')}
            className={`px-4 py-2 rounded-full text-sm font-semibold ${
              filter === 'inspected' ? 'bg-blue-600 text-white' : 'bg-gray-100 text-gray-600'
            }`}
          >
            {interfaceLabel("housekeeping.inspected", "Inspected")}
          </button>
        </div>
      </div>

      {/* Rooms List */}
      <div className="p-4 space-y-3">
        {rooms.map((room) => (
          <Card key={room.id} className="hover:shadow-md transition">
            <CardContent className="p-4">
              <div className="flex items-center justify-between mb-3">
                <div>
                  <h3 className="text-2xl font-bold">{interfaceLabel("experience.room", "Room")} {room.room_number}</h3>
                  <p className="text-sm text-gray-600">{room.room_type} - Kat {room.floor}</p>
                </div>
                <Badge className={getRoomStatusBadge(getRoomHousekeepingStatus(room))}>
                  {STATUS_LABELS[getRoomHousekeepingStatus(room)] || getRoomHousekeepingStatus(room)}
                </Badge>
              </div>

              {room.priority === 'urgent' && (
                <div className="bg-red-50 text-red-700 text-sm p-2 rounded mb-3 flex items-center gap-1.5">
                  <Zap className="w-4 h-4" /> Öncelikli: Misafir kısa süre içinde giriş yapacak
                </div>
              )}

              {room.notes && (
                <div className="bg-yellow-50 text-yellow-800 text-sm p-2 rounded mb-3 flex items-start gap-1.5">
                  <FileText className="w-3.5 h-3.5 mt-0.5 shrink-0" />
                  <span>{room.notes}</span>
                </div>
              )}

              <div className="flex gap-2">
                {getRoomHousekeepingStatus(room) === 'dirty' && (
                  <>
                    <Button
                      size="sm"
                      onClick={() => handleStartCleaning(room)}
                      className="flex-1 bg-blue-600 hover:bg-blue-700"
                    >
                      Temizliğe başla
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => handleQuickStatusUpdate(room.id, room.room_number, 'cleaning')}
                      className="px-3"
                      title="Hızlı: Kontrol listesi olmadan temizleniyor olarak işaretle"
                    >
                      <Zap className="w-4 h-4" />
                    </Button>
                  </>
                )}
                {getRoomHousekeepingStatus(room) === 'cleaning' && (
                  <Button
                    size="sm"
                    onClick={() => handleQuickStatusUpdate(room.id, room.room_number, 'inspected')}
                    className="flex-1 bg-green-600 hover:bg-green-700"
                  >
                    Temizlik bitti
                  </Button>
                )}
                {getRoomHousekeepingStatus(room) === 'inspected' && (
                  <Button
                    size="sm"
                    onClick={() => handleQuickStatusUpdate(room.id, room.room_number, 'clean')}
                    className="flex-1 bg-green-600 hover:bg-green-700"
                  >
                    Oda hazır
                  </Button>
                )}
              </div>

              {room.last_cleaned_at && (
                <div className="text-xs text-gray-500 mt-2">
                  Last cleaned: {new Date(room.last_cleaned_at).toLocaleString('tr-TR')}
                </div>
              )}
            </CardContent>
          </Card>
        ))}

        {rooms.length === 0 && (
          <Card>
            <CardContent className="text-center py-12">
              <Sparkles className="w-16 h-16 mx-auto text-gray-400 mb-4" />
              <p className="text-gray-600">{EMPTY_LABELS[filter]}</p>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
};

export default HousekeepingMobileApp;
