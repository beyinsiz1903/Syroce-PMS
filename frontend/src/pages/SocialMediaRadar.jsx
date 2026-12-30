import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { useState, useEffect } from 'react';
import axios from 'axios';
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import {
  Instagram, Twitter, Facebook, Shield, CornerDownRight, Settings, Inbox,
  LayoutDashboard, Link2, Activity, Zap, Plus, Edit2, Trash2
} from 'lucide-react';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { Input } from '@/components/ui/input';
import SetupNotice from '@/components/SetupNotice';
import { confirmDialog } from '@/lib/dialogs';

// Bu sürümde hiçbir sosyal medya platformuna gerçek bağlantı yok. Ekran örnek
// mesaj göstermez ve "bağlandı" demez; eksik olanı ve kimin tamamlayacağını yazar.
const PROVIDERS = [
  { id: 'instagram', name: 'Instagram', scope: 'Gönderi yorumları, bahsetmeler ve mesajlar', icon: Instagram, tone: 'bg-pink-50 text-pink-600', missing: 'Meta uygulama bağlantısı' },
  { id: 'facebook', name: 'Facebook Messenger', scope: 'Sayfa mesajları ve yorumlar', icon: Facebook, tone: 'bg-blue-50 text-blue-600', missing: 'Meta uygulama bağlantısı' },
  { id: 'twitter', name: 'X (Twitter)', scope: 'Bahsetmeler ve doğrudan mesajlar', icon: Twitter, tone: 'bg-slate-100 text-slate-800', missing: 'X geliştirici uygulaması bağlantısı' },
];

const SocialMediaRadar = () => {
  const { t } = useTranslation();
  
  // Tab State
  const [activeTab, setActiveTab] = useState('radar');
  
  const [isAddRuleModalOpen, setIsAddRuleModalOpen] = useState(false);
  const [newRule, setNewRule] = useState({ name: '', keywords: '', reply: '' });
  const [editingRuleId, setEditingRuleId] = useState(null);
  const [rulesLoading, setRulesLoading] = useState(true);
  const [ruleSaving, setRuleSaving] = useState(false);
  const [automationRules, setAutomationRules] = useState([]);

  useEffect(() => {
    let active = true;
    axios.get('/social-media/automation-rules')
      .then(({ data }) => { if (active) setAutomationRules(Array.isArray(data) ? data : []); })
      .catch((error) => {
        console.error('Automation rules could not be loaded:', error);
        toast.error(displayErrorMessage(error?.response?.data?.detail || 'Otomasyon kuralları yüklenemedi'));
      })
      .finally(() => { if (active) setRulesLoading(false); });
    return () => { active = false; };
  }, []);

  const openNewRule = () => {
    setEditingRuleId(null);
    setNewRule({ name: '', keywords: '', reply: '', active: true });
    setIsAddRuleModalOpen(true);
  };

  const openEditRule = (rule) => {
    setEditingRuleId(rule.id);
    setNewRule({
      name: rule.name,
      keywords: rule.keywords.join(', '),
      reply: rule.reply,
      active: rule.active !== false,
    });
    setIsAddRuleModalOpen(true);
  };

  const handleSaveRule = async () => {
    if (!newRule.name || !newRule.keywords || !newRule.reply) {
      toast.error(t('messages.error.fillAllFields'));
      return;
    }
    const keywordArray = newRule.keywords.split(',').map(k => k.trim()).filter(k => k);
    if (!keywordArray.length) {
      toast.error('En az bir tetikleyici kelime girin');
      return;
    }
    const payload = {
      name: newRule.name.trim(),
      keywords: keywordArray,
      reply: newRule.reply.trim(),
      active: newRule.active !== false,
    };
    setRuleSaving(true);
    try {
      const { data } = editingRuleId
        ? await axios.put(`/social-media/automation-rules/${editingRuleId}`, payload)
        : await axios.post('/social-media/automation-rules', payload);
      setAutomationRules(prev => editingRuleId
        ? prev.map(rule => rule.id === editingRuleId ? data : rule)
        : [data, ...prev]);
      setIsAddRuleModalOpen(false);
      setEditingRuleId(null);
      setNewRule({ name: '', keywords: '', reply: '', active: true });
      toast.success(editingRuleId ? 'Kural güncellendi' : 'Kural oluşturuldu');
    } catch (error) {
      toast.error(displayErrorMessage(error?.response?.data?.detail || 'Kural kaydedilemedi'));
    } finally {
      setRuleSaving(false);
    }
  };

  const handleDeleteRule = async (rule) => {
    const confirmed = await confirmDialog({
      title: 'Otomasyon kuralını sil',
      message: `“${rule.name}” kuralı kalıcı olarak silinsin mi?`,
      confirmText: 'Sil',
      destructive: true,
    });
    if (!confirmed) return;
    try {
      await axios.delete(`/social-media/automation-rules/${rule.id}`);
      setAutomationRules(prev => prev.filter(item => item.id !== rule.id));
      toast.success('Kural silindi');
    } catch (error) {
      toast.error(displayErrorMessage(error?.response?.data?.detail || 'Kural silinemedi'));
    }
  };

  const renderAutomationTab = () => (
    <div className="max-w-4xl mx-auto space-y-6 animate-in fade-in duration-500">
      <div className="flex justify-between items-center bg-white p-6 rounded-xl border border-slate-200 shadow-sm">
        <div>
          <h2 className="text-lg font-bold text-slate-800 flex items-center gap-2">
            <Zap className="w-5 h-5 text-amber-500" /> Kural Tabanlı Otomasyon
          </h2>
          <p className="text-sm text-slate-500 mt-1">Sık sorulan sorular için anahtar kelimeye bağlı hazır yanıtlar tanımlayın. Kurallar kaydedilir; bir hesap bağlanana kadar yanıt gönderilmez.</p>
        </div>
        <Button onClick={openNewRule} className="bg-indigo-600 hover:bg-indigo-700 text-white shadow-sm">
          <Plus className="w-4 h-4 mr-2" /> Yeni Kural Ekle
        </Button>
      </div>

      <div className="space-y-4">
        {rulesLoading && <div className="py-10 text-center text-sm text-slate-500">Kurallar yükleniyor...</div>}
        {!rulesLoading && automationRules.length === 0 && (
          <Card className="border-dashed border-slate-300">
            <CardContent className="py-10 text-center text-sm text-slate-500">Henüz otomasyon kuralı yok. İlk kuralınızı ekleyin.</CardContent>
          </Card>
        )}
        {automationRules.map((rule) => (
          <Card key={rule.id} className={`border-slate-200 shadow-sm transition-all ${rule.active ? 'border-l-4 border-l-emerald-500' : 'opacity-75 grayscale-[0.5]'}`}>
            <CardContent className="p-5 flex flex-col md:flex-row gap-6">
              <div className="flex-1 space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="font-bold text-slate-900 text-base">{rule.name}</h3>
                  <Badge variant="outline" className={rule.active ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-slate-100 text-slate-500'}>
                    {rule.active ? 'Hazır, bağlantı bekliyor' : 'Pasif'}
                  </Badge>
                </div>
                <div>
                  <div className="text-xs font-semibold text-slate-500 mb-1.5 uppercase tracking-wider">Tetikleyici Kelimeler</div>
                  <div className="flex flex-wrap gap-1.5">
                    {rule.keywords.map(kw => (
                      <span key={kw} className="bg-slate-100 border border-slate-200 text-slate-700 text-xs px-2 py-0.5 rounded-md font-medium">
                        "{kw}"
                      </span>
                    ))}
                  </div>
                </div>
                <div className="pt-2">
                  <div className="text-xs font-semibold text-slate-500 mb-1.5 uppercase tracking-wider">Otomatik Gönderilecek Yanıt</div>
                  <div className="bg-indigo-50/50 border border-indigo-100 text-indigo-900 text-sm p-3 rounded-lg flex items-start gap-2 relative">
                     <CornerDownRight className="w-4 h-4 text-indigo-300 mt-0.5 shrink-0" />
                     {rule.reply}
                  </div>
                </div>
              </div>
              <div className="flex flex-row md:flex-col items-center justify-center gap-2 border-t md:border-t-0 md:border-l border-slate-100 pt-4 md:pt-0 md:pl-6 shrink-0">
                <Button variant="outline" size="sm" className="w-full md:w-auto text-slate-600 hover:text-indigo-600" onClick={() => openEditRule(rule)}>
                  <Edit2 className="w-3.5 h-3.5 md:mr-0 lg:mr-2" /> <span className="hidden lg:inline">Düzenle</span>
                </Button>
                <Button variant="outline" size="sm" className="w-full md:w-auto text-slate-600 hover:text-red-600" onClick={() => handleDeleteRule(rule)}>
                  <Trash2 className="w-3.5 h-3.5 md:mr-0 lg:mr-2" /> <span className="hidden lg:inline">Sil</span>
                </Button>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );

  const renderSettingsTab = () => (
    <div className="max-w-3xl mx-auto">
      <Card className="border-slate-200 shadow-sm">
        <CardHeader className="bg-slate-50/50 border-b border-slate-100">
          <CardTitle className="flex items-center gap-2 text-slate-800 text-lg">
            <Shield className="w-5 h-5 text-indigo-600" /> Hesap Bağlantıları
          </CardTitle>
          <CardDescription>Platformların durumu ve her biri için eksik olan.</CardDescription>
        </CardHeader>
        <CardContent className="p-6 space-y-4">
          {PROVIDERS.map(({ id, name, scope, icon: Icon, tone, missing }) => (
            <div key={id} data-testid={`social-provider-${id}`} className="flex items-center justify-between gap-4 p-4 border border-slate-200 rounded-xl bg-white shadow-sm">
              <div className="flex items-center gap-4">
                <div className={`w-12 h-12 rounded-full flex items-center justify-center shrink-0 ${tone}`}>
                  <Icon className="w-6 h-6" />
                </div>
                <div>
                  <h4 className="font-bold text-slate-900">{name}</h4>
                  <p className="text-sm text-slate-500">{scope}</p>
                  <p className="text-xs text-amber-700 mt-1">Eksik: {missing}</p>
                </div>
              </div>
              <Button variant="outline" disabled>
                <Link2 className="w-4 h-4 mr-2" /> Henüz bağlanamıyor
              </Button>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );

  const renderPendingTab = (text) => (
    <div className="max-w-3xl mx-auto">
      <Card className="border-dashed border-slate-300">
        <CardContent className="py-10 text-center text-sm text-slate-500">{text}</CardContent>
      </Card>
    </div>
  );

  return (
    <div className="p-4 md:p-6 max-w-7xl mx-auto space-y-6 animate-in fade-in slide-in-from-bottom-4 duration-700">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 mb-2">
        <div>
          <h1 className="text-2xl font-bold text-slate-900 tracking-tight flex items-center gap-2">
            <LayoutDashboard className="w-6 h-6 text-indigo-600" />
            Sosyal Medya Radarı
          </h1>
          <p className="text-sm text-slate-500 mt-1">Otelinizden bahsedenleri ve sosyal medya mesajlarını tek ekranda toplar.</p>
        </div>
      </div>

      <SetupNotice
        testId="social-radar-setup"
        title="Sosyal medya bağlantısı henüz kurulamıyor"
        missing={['Syroce tarafında Meta (Instagram, Facebook) ve X uygulama bağlantısı']}
        where="Bu ekrandan ya da otel ayarlarından açılamaz; bağlantı Syroce'nin sonraki bir sürümünde eklenmeli."
        now="Otomasyon kurallarınızı hazırlayıp kaydedebilirsiniz. Bahsetmeler ve mesajlar gelmez, yanıt gönderilmez."
      />

      <Tabs value={activeTab} onValueChange={setActiveTab} className="w-full mt-4">
          <TabsList className="bg-slate-100/60 p-1 mb-6 rounded-xl border border-slate-200 inline-flex h-auto gap-1">
            <TabsTrigger value="radar" className="rounded-lg data-[state=active]:bg-white data-[state=active]:shadow-sm data-[state=active]:text-indigo-600 px-6 py-2.5 transition-all font-semibold">
              <Activity className="w-4 h-4 mr-2" /> Genel Bakış
            </TabsTrigger>
            <TabsTrigger value="inbox" className="rounded-lg data-[state=active]:bg-white data-[state=active]:shadow-sm data-[state=active]:text-indigo-600 px-6 py-2.5 transition-all font-semibold relative">
              <Inbox className="w-4 h-4 mr-2" /> Gelen Kutusu
            </TabsTrigger>
            <TabsTrigger value="settings" className="rounded-lg data-[state=active]:bg-white data-[state=active]:shadow-sm data-[state=active]:text-indigo-600 px-6 py-2.5 transition-all font-semibold">
              <Settings className="w-4 h-4 mr-2" /> Bağlantılar
            </TabsTrigger>
            <TabsTrigger value="automation" className="rounded-lg data-[state=active]:bg-white data-[state=active]:shadow-sm data-[state=active]:text-indigo-600 px-6 py-2.5 transition-all font-semibold">
              <Zap className="w-4 h-4 mr-2" /> Otomasyon
            </TabsTrigger>
          </TabsList>

          <TabsContent value="radar" className="outline-none">
            {renderPendingTab('Bağlantı kurulduğunda otelinizden bahseden paylaşımlar burada listelenecek.')}
          </TabsContent>

          <TabsContent value="inbox" className="outline-none">
            {renderPendingTab('Bağlantı kurulduğunda sosyal medya mesajları burada görünecek.')}
          </TabsContent>

          <TabsContent value="settings" className="outline-none">
            {renderSettingsTab()}
          </TabsContent>
          <TabsContent value="automation" className="outline-none">
            {renderAutomationTab()}
          </TabsContent>
        </Tabs>

      <Dialog open={isAddRuleModalOpen} onOpenChange={(open) => {
        setIsAddRuleModalOpen(open);
        if (!open) setEditingRuleId(null);
      }}>
        <DialogContent className="bg-white border-slate-200 text-slate-900 sm:max-w-lg">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-xl font-bold">
              <Zap className="w-5 h-5 text-amber-500" /> {editingRuleId ? 'Otomasyon Kuralını Düzenle' : 'Yeni Otomasyon Kuralı Ekle'}
            </DialogTitle>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <label className="text-sm font-semibold text-slate-700">Kural Adı</label>
              <Input 
                placeholder="Örn: Wi-Fi Şifresi, Check-in Saati" 
                value={newRule.name}
                onChange={(e) => setNewRule({...newRule, name: e.target.value})}
              />
            </div>
            <label className="flex items-center gap-2 text-sm font-semibold text-slate-700">
              <input
                type="checkbox"
                checked={newRule.active !== false}
                onChange={(e) => setNewRule({...newRule, active: e.target.checked})}
              />
              Kural aktif
            </label>
            <div className="space-y-2">
              <label className="text-sm font-semibold text-slate-700">Tetikleyici Kelimeler (Virgülle ayırın)</label>
              <Input 
                placeholder="Örn: wifi, şifre, internet" 
                value={newRule.keywords}
                onChange={(e) => setNewRule({...newRule, keywords: e.target.value})}
              />
              <p className="text-xs text-slate-500">Bir hesap bağlandığında, mesajında bu kelimelerden biri geçen misafire yanıt gönderilir.</p>
            </div>
            <div className="space-y-2">
              <label className="text-sm font-semibold text-slate-700">Otomatik Yanıt Şablonu</label>
              <textarea 
                className="w-full flex min-h-[100px] rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50"
                placeholder="Bu kural tetiklendiğinde müşteriye gönderilecek otomatik mesajı yazın..."
                value={newRule.reply}
                onChange={(e) => setNewRule({...newRule, reply: e.target.value})}
              />
            </div>
          </div>
          <div className="flex justify-end gap-3 mt-4">
            <Button variant="outline" onClick={() => setIsAddRuleModalOpen(false)} disabled={ruleSaving}>İptal</Button>
            <Button className="bg-indigo-600 hover:bg-indigo-700 text-white" onClick={handleSaveRule} disabled={ruleSaving}>
              {ruleSaving ? 'Kaydediliyor...' : editingRuleId ? 'Değişiklikleri Kaydet' : 'Kaydet'}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default SocialMediaRadar;
