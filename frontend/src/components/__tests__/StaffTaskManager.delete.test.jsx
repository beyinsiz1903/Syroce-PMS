import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { axiosDelete, axiosGet, axiosPut, axiosPost } = vi.hoisted(() => ({
  axiosDelete: vi.fn(),
  axiosPost: vi.fn(),
  axiosGet: vi.fn(),
  axiosPut: vi.fn(),
}));

vi.mock('axios', () => ({
  default: {
    delete: axiosDelete,
    get: axiosGet,
    post: axiosPost,
    put: axiosPut,
  },
}));

const translate = vi.hoisted(() => (key, options) => key.endsWith('.deleteConfirmDescription')
    ? `Delete ${options?.title ?? '{{title}}'}`
    : key.endsWith('.cleanupDone') ? `Cleaned ${options?.count ?? '{{count}}'}` : key);
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: translate }),
}));

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

import StaffTaskManager from '@/components/StaffTaskManager';

describe('StaffTaskManager destructive actions', () => {
  beforeEach(() => {
    axiosDelete.mockReset();
    axiosGet.mockReset();
    axiosPut.mockReset();
    axiosGet.mockResolvedValue({
      data: {
        tasks: [{
          id: 'task-a',
          title: 'Audit task',
          task_type: 'maintenance',
          department: 'engineering',
          priority: 'normal',
          room_id: '101',
          status: 'pending',
        }],
      },
    });
    axiosDelete.mockResolvedValue({ data: { success: true } });
    axiosPut.mockResolvedValue({ data: { success: true } });
  });

  afterEach(() => cleanup());

  it('loads every task page instead of silently hiding records after page one', async () => {
    const task = { task_type: 'maintenance', department: 'engineering', priority: 'normal', room_id: '101', status: 'pending' };
    axiosGet.mockImplementation((path, options) => Promise.resolve({ data: {
      total: 2, tasks: [{ ...task, id: `page-${options.params.page}`, title: `Task page ${options.params.page}` }],
    } }));
    render(<StaffTaskManager />);
    expect(await screen.findByText('Task page 2')).toBeInTheDocument();
    expect(screen.getByText('Task page 1')).toBeInTheDocument();
    expect(axiosGet).toHaveBeenCalledWith('/pms/staff-tasks', { params: { page: 2, page_size: 200 } });
  });

  it('requires explicit confirmation before permanently deleting a task', async () => {
    render(<StaffTaskManager />);

    await screen.findByText('Audit task');
    fireEvent.click(screen.getByRole('button', { name: 'pmsComponents.staff.deleteTaskAria' }));

    expect(axiosDelete).not.toHaveBeenCalled();
    expect(screen.getByText('pmsComponents.staff.deleteConfirmTitle')).toBeInTheDocument();
    expect(screen.getByText('Delete Audit task')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'pmsComponents.staff.deleteConfirmAction' }));

    await waitFor(() => expect(axiosDelete).toHaveBeenCalledWith('/pms/staff-tasks/task-a'));
  });

  it('requires explicit confirmation before bulk-deleting empty tasks', async () => {
    render(<StaffTaskManager />);

    await screen.findByText('Audit task');
    fireEvent.click(screen.getByRole('button', { name: 'pmsComponents.staff.cleanupEmpty' }));

    expect(axiosDelete).not.toHaveBeenCalled();
    expect(screen.getByText('pmsComponents.staff.cleanupConfirmTitle')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'pmsComponents.staff.cleanupConfirmAction' }));

    await waitFor(() => expect(axiosDelete).toHaveBeenCalledWith('/pms/staff-tasks/cleanup-empty'));
  });

  it('transfers the same task with its observed owner and displays its history', async () => {
    const task = {
      id: 'a', title: 'Pilot', status: 'in_progress', department: 'engineering', assigned_to: 'Teknisyen',
      task_type: 'maintenance', room_id: '118', priority: 'normal', due_at: '2026-12-05T06:00:00Z',
    };
    axiosGet.mockResolvedValue({ data: { tasks: [task] } });
    axiosPost.mockImplementationOnce(async () => {
      const event = { kind: 'handoff', at: '2026-12-04T17:00:00Z', by_name: 'Vardiya sorumlusu',
        from_assignee: task.assigned_to, from_department: task.department,
        department: 'housekeeping', assigned_to: 'Kat görevlisi', due_at: task.due_at };
      axiosGet.mockResolvedValue({ data: { tasks: [
        { ...task, department: event.department, assigned_to: event.assigned_to, activity: [event] },
      ] } });
      return { data: {} };
    });
    render(<StaffTaskManager />);
    fireEvent.click(await screen.findByRole('button', { name: 'Departmana devret' }));
    expect(screen.getByRole('button', { name: 'Devri kaydet' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Teslim alacak departman'), { target: { value: 'housekeeping' } });
    fireEvent.change(screen.getByLabelText('Teslim alacak personel'), { target: { value: 'Kat görevlisi' } });
    fireEvent.click(screen.getByRole('button', { name: 'Devri kaydet' }));
    expect(await screen.findByText('Görev geçmişi')).toBeInTheDocument();
    expect(axiosPost).toHaveBeenCalledWith('/pms/staff-tasks/a/handoff', {
      previous_department: 'engineering', previous_assignee: 'Teknisyen', previous_revision: 0,
      department: 'housekeeping', assigned_to: 'Kat görevlisi',
    });
    expect(screen.getByText(/Teknisyen.*→.*Kat görevlisi/)).toBeInTheDocument();
  });

  it('keeps guest QR tasks immutable and requires a result when completing', async () => {
    axiosGet.mockResolvedValue({
      data: {
        tasks: [{
          id: 'guest-qr:req-1',
          title: 'Ek havlu',
          task_type: 'guest_request',
          department: 'housekeeping',
          priority: 'normal',
          room_id: '208',
          room_number: '208',
          status: 'in_progress',
          source: 'guest_qr',
        }],
      },
    });

    render(<StaffTaskManager currentUser={{ name: 'Ayşe' }} />);

    await screen.findByText('Ek havlu');
    expect(screen.queryByRole('button', { name: 'pmsComponents.staff.deleteTaskAria' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'pmsComponents.staff.complete' }));
    fireEvent.change(screen.getByLabelText('Misafire gönderilecek mesaj'), {
      target: { value: 'Havlular teslim edildi.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Tamamla ve misafire bildir' }));

    await waitFor(() => expect(axiosPut).toHaveBeenCalledWith('/pms/staff-tasks/guest-qr:req-1', {
      status: 'completed',
      resolution_note: 'Havlular teslim edildi.',
      assigned_to: 'Ayşe',
    }));
  });

  it('flags an overdue reply and sends a linked response while keeping the task open', async () => {
    axiosGet.mockResolvedValue({ data: { tasks: [{
      id: 'guest-qr:req-2', title: 'Wi-Fi yardımı', task_type: 'guest_request',
      department: 'maintenance', room_id: '208', status: 'in_progress', source: 'guest_qr',
      qr_response_due_at: new Date(Date.now() - 60000).toISOString(), guest_follow_up: 'Bağlanınca oturum kapanıyor.',
    }] } });
    render(<StaffTaskManager />);
    expect(await screen.findByText(/hedef süre aşıldı/)).toBeInTheDocument();
    expect(screen.getByText('Bağlanınca oturum kapanıyor.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Misafire yanıt yaz' }));
    fireEvent.change(screen.getByLabelText('Misafire gönderilecek mesaj'), { target: { value: 'Teknik ekip kontrol ediyor.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Yanıtı gönder' }));
    await waitFor(() => expect(axiosPut).toHaveBeenCalledWith('/pms/staff-tasks/guest-qr:req-2', {
      guest_reply: 'Teknik ekip kontrol ediyor.',
    }));
  });
});
