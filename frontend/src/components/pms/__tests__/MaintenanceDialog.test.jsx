import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import { toast } from 'sonner';
import MaintenanceDialog from '../MaintenanceDialog';

vi.mock('axios', () => ({ default: { post: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key }) }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

describe('maintenance work order dialog', () => {
  it('guides the operator in Turkish and refuses an empty description', () => {
    render(<MaintenanceDialog open onClose={vi.fn()} setMaintenanceForm={vi.fn()}
      maintenanceForm={{ room_id: 'room-1', room_number: '902', description: '' }} />);

    expect(screen.getByPlaceholderText('Sorunu kısaca yazın')).toBeInTheDocument();
    expect(screen.getByText('Arıza türünü seçin')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'maintenance.createWorkOrder' }));
    expect(toast.error).toHaveBeenCalledWith('Lütfen bir açıklama girin');
    expect(axios.post).not.toHaveBeenCalled();
  });
});
