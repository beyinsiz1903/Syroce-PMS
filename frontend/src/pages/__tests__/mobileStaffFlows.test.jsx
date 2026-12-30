import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import HousekeepingMobileApp from '../HousekeepingMobileApp';
import StaffMobileApp from '../StaffMobileApp';
import CorporateSalesPage from '../CorporateSalesPage';

vi.mock('axios');
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }));

beforeEach(() => { vi.clearAllMocks(); axios.put.mockResolvedValue({ data: {} }); axios.post.mockResolvedValue({ data: { id: 'w1' } }); });

describe('mobil personel akışları', () => {
  it('denetlenen odayı sunucunun kabul ettiği temiz durumuna geçirir', async () => {
    axios.get.mockResolvedValue({ data: { rooms: [{ id: 'r1', room_number: '101', housekeeping_status: 'inspected' }] } });
    render(<HousekeepingMobileApp user={{ name: 'Ayşe' }} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Oda hazır' }));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/pms/housekeeping/rooms/r1/status', { status: 'clean' }));
  });

  it('temizliği süren odaları ayrı sekmede ister', async () => {
    axios.get.mockResolvedValue({ data: { rooms: [] } });
    render(<HousekeepingMobileApp user={{}} />);
    expect(await screen.findByText('Temizlenecek oda yok.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Temizleniyor' }));
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/pms/housekeeping/rooms', { params: { status_filter: 'cleaning' } }));
  });

  it('arıza bildirimini iş emri olarak gönderir', async () => {
    axios.get.mockImplementation((url) => Promise.resolve({ data: url === '/housekeeping/checklist' ? { items: [] } : { rooms: [{ id: 'r1', room_number: '101', housekeeping_status: 'dirty' }] } }));
    render(<HousekeepingMobileApp user={{}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Temizliğe başla' }));
    fireEvent.click(await screen.findByRole('button', { name: /Arıza bildir/ }));
    fireEvent.change(await screen.findByLabelText('Açıklama'), { target: { value: 'Musluk damlatıyor' } });
    fireEvent.click(screen.getByRole('button', { name: 'Teknik servise gönder' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/maintenance/work-orders', expect.objectContaining({ room_id: 'r1', room_number: '101', description: 'Musluk damlatıyor' })));
  });

  it('görev notunu sunucunun sakladığı alanla kaydeder', async () => {
    axios.get.mockResolvedValue({ data: { tasks: [{ id: 't1', title: 'Havlu', status: 'in_progress', priority: 'high' }] } });
    render(<StaffMobileApp user={{}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Göreve not ekle' }));
    fireEvent.change(screen.getByPlaceholderText('Bu görevle ilgili not yazın...'), { target: { value: ' Teslim edildi ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Notu kaydet' }));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/pms/staff-tasks/t1', { resolution_note: 'Teslim edildi' }));
  });

  it('satış sayfasında yalnız otelin sözleşmelerini gösterir', async () => {
    axios.get.mockResolvedValue({ data: { contracts: [] } });
    render(<MemoryRouter><CorporateSalesPage tenant={{ currency: 'TRY' }} /></MemoryRouter>);
    expect(await screen.findByText('Henüz kurumsal sözleşme bulunmuyor.')).toBeInTheDocument();
    expect(screen.queryByText(/145,000|Sarah Johnson/)).toBeNull();
  });
});
