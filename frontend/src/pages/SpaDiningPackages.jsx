import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { useState, useEffect } from 'react';
import ScheduleInput from '@/components/ScheduleInput';
import SpaResidentTarget from '@/components/spa/SpaResidentTarget';
import PackageTariffForm from '@/components/spa/PackageTariffForm';
import PackageAllowances from '@/components/spa/PackageAllowances';
import axios from 'axios';
import { toast } from 'sonner';
import { Sparkles, Utensils, CalendarPlus, Loader2, Clock, CheckCircle } from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent, CardDescription, CardFooter } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Switch } from '@/components/ui/switch';
import { formatSpaTime, spaDateTimeInput, spaWallTimeToUtc } from '@/lib/spaTime';
import MaybeLayout from '@/components/MaybeLayout';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';

const SpaDiningPackages = ({ user, tenant, onLogout, embedded = false }) => {
  const [catalog, setCatalog] = useState({});
  const [cancelId, setCancelId] = useState(null);
  const [reason, setReason] = useState('');
  const [target, setTarget] = useState(null);
  const currency = tenant?.currency || cachedTenantCurrency();
  const [loading, setLoading] = useState(false);
  const [packages, setPackages] = useState([]);
  const [bookings, setBookings] = useState([]);
  const [submitting, setSubmitting] = useState(false);

  const [resources, setResources] = useState({ therapists: [], rooms: [], tables: [], stays: [] });

  // Form state
  const [formData, setFormData] = useState({
    package_id: '',
    spa_therapist_id: '',
    spa_room_id: '',
    dining_outlet_id: '',
    dining_table_number: '',
    starts_at: '',
    guest_name: '',
    guest_phone: '',
    reservation_id: '',
    charge_to_room: false
  });

  useEffect(() => {
    fetchData();
  }, []);

  const fetchData = async () => {
    try {
      setLoading(true);
      const pkgRes = await axios.get('/spa-dining/packages');
      setPackages(pkgRes.data.packages || []);
      setCatalog(pkgRes.data);
      if (pkgRes.data.can_schedule !== false) {
        const [bkRes, resourceRes] = await Promise.all([axios.get('/spa-dining/bookings'), axios.get('/spa-dining/resources')]);
        setResources(resourceRes.data);
        setFormData(prev => ({ ...prev, starts_at: prev.starts_at || spaDateTimeInput(new Date(), resourceRes.data.timezone) }));
        setBookings(bkRes.data.bookings || []);
      }
      if (pkgRes.data.packages?.length > 0) {
        setFormData(prev => ({ ...prev, package_id: pkgRes.data.packages.some(pkg => pkg.id === prev.package_id)
          ? prev.package_id : pkgRes.data.packages[0].id }));
      }
    } catch (err) {
      console.error(err);
      toast.error('Paket verileri yüklenemedi.');
    } finally {
      setLoading(false);
    }
  };

  const chosen = packages.find(pkg => pkg.id === formData.package_id);
  const roomSaleReady = Boolean(chosen?.tax_tariff && target);

  const handleInputChange = (e) => {
    const { name, value, type, checked } = e.target;
    setFormData(prev => ({
      ...prev,
      [name]: type === 'checkbox' ? checked : value
    }));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (formData.charge_to_room && !roomSaleReady) return;
    if (!formData.guest_name) {
      toast.error('Misafir adı zorunludur.');
      return;
    }

    try {
      setSubmitting(true);
      const payload = {
        ...formData,
        reservation_id: formData.charge_to_room ? target.reservation_id : (formData.reservation_id || null),
        folio_id: formData.charge_to_room ? target.folio_id : null,
        expected_tariff_id: formData.charge_to_room ? chosen.tax_tariff.id : null,
        starts_at: spaWallTimeToUtc(formData.starts_at, resources.timezone)
      };
      await axios.post('/spa-dining/bookings', payload);
      toast.success('Paket rezervasyonu başarıyla oluşturuldu!');
      
      // Reset form but keep package and date
      setFormData(prev => ({
        ...prev,
        guest_name: '',
        guest_phone: '',
        reservation_id: '',
        charge_to_room: false
      }));
      fetchData();
    } catch (err) {
      console.error(err);
      toast.error(displayErrorMessage(err.response?.data?.detail || 'Rezervasyon oluşturulamadı. Müsaitlik durumunu kontrol edin.'));
    } finally {
      setSubmitting(false);
    }
  };

  async function cancelMeal(booking) {
    setSubmitting(true);
    try {
      await axios.post(`/spa-dining/bookings/${booking.id}/cancel-dining`, { reason: reason.trim() });
      toast.success('Yemek rezervasyonu iptal edildi. İade misafir folyosuna işlendi.');
      setCancelId(null);
      await fetchData();
    } catch (err) {
      toast.error(displayErrorMessage(err.response?.data?.detail || 'İade doğrulanamadı. İşlem kaydını yenileyin.'));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <MaybeLayout embedded={embedded} user={user} tenant={tenant} onLogout={onLogout} currentModule="spa_dining_packages">
      <div className="max-w-7xl mx-auto px-4 py-6 space-y-6">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2">
              <Sparkles className="w-6 h-6 text-pink-600" />
              SPA & Restoran Paketleri
            </h1>
            <p className="text-sm text-gray-500 mt-1">Lüks dinlenme ve gurme yemek deneyimlerini tek kalemde yönetin.</p>
          </div>
          <Button variant="outline" onClick={fetchData} disabled={loading}>
            Yenile
          </Button>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          {/* New Booking Form */}
          {catalog.can_schedule !== false && <div className="lg:col-span-1">
            <Card>
              <CardHeader>
                <CardTitle className="text-lg flex items-center gap-2">
                  <CalendarPlus className="w-5 h-5 text-indigo-600" /> Yeni Paket Rezervasyonu
                </CardTitle>
              </CardHeader>
              <form onSubmit={handleSubmit}>
                <CardContent className="space-y-4">
                  <div className="space-y-2">
                    <Label>Paket Seçimi</Label>
                    <select 
                      name="package_id" 
                      value={formData.package_id} 
                      onChange={handleInputChange}
                      className="flex h-10 w-full items-center justify-between rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background placeholder:text-muted-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {packages.map(pkg => (
                        <option key={pkg.id} value={pkg.id}>{pkg.name} ({formatCurrency(pkg.price, pkg.currency || currency)})</option>
                      ))}
                    </select>
                  </div>
                  
                  <div className="space-y-2">
                    <Label>Misafir Adı</Label>
                    <Input name="guest_name" value={formData.guest_name} onChange={handleInputChange} required placeholder="Örn: Jane Doe" />
                  </div>

                  {[
                    ['spa_therapist_id', 'Terapist', resources.therapists],
                    ['spa_room_id', 'Terapi odası', resources.rooms],
                  ].map(([name, label, options]) => (
                    <label key={name} className="block">{label}
                      <select required className="block w-full" name={name} value={formData[name]} onChange={handleInputChange}>
                        <option value="">Seçin</option>
                        {options.map(option => <option key={option.id} value={option.id}>{option.name}</option>)}
                      </select>
                    </label>
                  ))}
                  <label className="block">Restoran ve masa
                    <select required className="block w-full" value={formData.dining_outlet_id ? JSON.stringify([formData.dining_outlet_id, formData.dining_table_number]) : ''}
                      onChange={event => {
                        const [outlet, number] = JSON.parse(event.target.value || '["",""]');
                        setFormData(prev => ({ ...prev, dining_outlet_id: outlet, dining_table_number: number }));
                      }}>
                      <option value="">Seçin</option>
                      {resources.tables.map(table => {
                        const value = JSON.stringify([table.outlet_id, String(table.table_number)]);
                        return <option key={value} value={value} disabled={!table.outlet_name}>
                          {table.outlet_name || 'İsimsiz satış noktası'} · Masa {table.table_number}
                        </option>;
                      })}
                    </select>
                  </label>
                  {!formData.charge_to_room && <label className="block">Konaklama
                    <select className="block w-full" name="reservation_id" required={formData.charge_to_room} value={formData.reservation_id} onChange={handleInputChange}>
                      <option value="">Seçin</option>
                      {resources.stays.map(stay => <option key={stay.id} value={stay.id} disabled={!stay.guest_name && !stay.room_number && !stay.booking_number}>
                        {[stay.room_number && `Oda ${stay.room_number}`, stay.guest_name, stay.booking_number].filter(Boolean).join(' · ') || 'Konaklama bilgileri eksik'}
                      </option>)}
                    </select>
                  </label>}

                  <div className="space-y-2">
                    <Label htmlFor="package_spa_start">Başlangıç Zamanı (SPA)</Label>
                    <ScheduleInput id="package_spa_start" type="datetime-local" value={formData.starts_at} onValueChange={value => setFormData(prev => ({ ...prev, starts_at: value }))} required />
                  </div>

                  <div className="flex items-center justify-between pt-2 border-t mt-4">
                    <Label className="text-sm font-medium cursor-pointer" htmlFor="charge_to_room">Ücreti Odaya Yansıt (Folyo)</Label>
                    <Switch id="charge_to_room" name="charge_to_room" checked={formData.charge_to_room} onCheckedChange={checked => { setTarget(null); setFormData(prev => ({ ...prev, charge_to_room: checked })); }} />
                  </div>
                  {formData.charge_to_room && (chosen?.tax_tariff
                    ? <SpaResidentTarget currency={chosen.currency} onTargetChange={setTarget} />
                    : <p role="alert">Bu iş günü için spa ve restoran KDV tarifesini muhasebeden tanımlayın.</p>)}
                </CardContent>
                <CardFooter>
                  <Button type="submit" className="w-full bg-indigo-600 hover:bg-indigo-700 text-white" disabled={submitting || !chosen || (formData.charge_to_room && !roomSaleReady)}>
                    {submitting ? <Loader2 className="w-4 h-4 animate-spin mr-2" /> : null}
                    Rezervasyonu Tamamla
                  </Button>
                </CardFooter>
              </form>
            </Card>
          </div>}

          {/* Bookings & Packages Info */}
          <div className="lg:col-span-2 space-y-6">
            {catalog.can_schedule !== false && <Card>
              <CardHeader>
                <CardTitle className="text-lg flex items-center gap-2">
                  <Utensils className="w-5 h-5 text-gray-500" /> Yaklaşan Paket Rezervasyonları
                </CardTitle>
              </CardHeader>
              <CardContent>
                {loading ? (
                  <div className="flex justify-center p-6"><Loader2 className="w-6 h-6 animate-spin text-gray-400" /></div>
                ) : bookings.length === 0 ? (
                  <div className="text-center py-8 bg-gray-50 rounded-lg border border-dashed border-gray-200">
                    <CheckCircle className="w-10 h-10 text-gray-300 mx-auto mb-3" />
                    <h3 className="text-sm font-medium text-gray-900">Kayıt bulunamadı</h3>
                  </div>
                ) : (
                  <div className="space-y-3">
                    {bookings.map(booking => (
                      <div key={booking.id} className="p-4 border rounded-xl bg-white hover:shadow-md transition-shadow">
                        <div className="flex justify-between items-start">
                          <div>
                            <h4 className="font-semibold text-gray-900">{booking.guest_name}</h4>
                            <p className="text-sm text-indigo-600 font-medium">{booking.package_name}</p>
                          </div>
                          <span className={`px-2 py-1 text-xs font-semibold rounded-full ${booking.status === 'confirmed' ? 'bg-green-100 text-green-700' : 'bg-gray-100 text-gray-700'}`}>
                            {booking.status === 'confirmed' ? 'Onaylandı' : booking.status}
                          </span>
                        </div>
                        <div className="mt-4 grid grid-cols-2 gap-4 text-sm text-gray-600">
                          <div className="flex items-center gap-2">
                            <Clock className="w-4 h-4 text-indigo-500" /> SPA: {formatSpaTime(booking.spa_start, resources.timezone)}
                          </div>
                          <div className="flex items-center gap-2">
                            <Utensils className="w-4 h-4 text-amber-500" /> Restoran: {formatSpaTime(booking.dining_start, resources.timezone)}
                          </div>
                        </div>
                        <div className="mt-3 text-right font-bold text-indigo-700">
                          {formatCurrency(booking.total_price - (booking.dining_cancellation?.gross || 0), booking.currency || currency)}
                        </div>
                        <div>
                          {booking.dining_cancellation ? (
                            <p>Yemek iptal edildi · İade {formatCurrency(booking.dining_cancellation.gross, booking.currency)}</p>
                          ) : booking.folio_charge_id && (cancelId === booking.id ? (
                            <div className="space-y-2">
                              <label>Yemek iptal nedeni<Input value={reason} maxLength={240} onChange={e => setReason(e.target.value)} /></label>
                              <Button disabled={submitting || reason.trim().length < 3} onClick={() => cancelMeal(booking)}>Yemeği iptal et ve folyoya iade et</Button>
                              <Button variant="outline" disabled={submitting} onClick={() => setCancelId(null)}>Vazgeç</Button>
                            </div>
                          ) : <Button variant="outline" onClick={() => { setCancelId(booking.id); setReason(''); }}>Yemek bileşenini iptal et</Button>)}
                        </div>
                        <PackageAllowances booking={booking} stays={resources.stays || []} />
                      </div>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {packages.map(pkg => (
                <div key={pkg.id} className="border rounded-xl p-4 bg-gradient-to-br from-indigo-50 to-pink-50 relative overflow-hidden">
                  <h4 className="font-bold text-gray-900 mb-1">{pkg.name}</h4>
                  <p className="text-xs text-gray-600 mb-3 line-clamp-2">{pkg.description}</p>
                  <div className="text-lg font-extrabold text-indigo-700">{formatCurrency(pkg.price, pkg.currency || currency)}</div>
                  {catalog.can_manage_tariffs && <PackageTariffForm pkg={pkg} day={catalog.business_date} onSaved={fetchData} />}
                  <Sparkles aria-hidden className="pointer-events-none w-16 h-16 text-white absolute -bottom-4 -right-4 opacity-50" />
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </MaybeLayout>
  );
};

export default SpaDiningPackages;
