import { PageHeader } from '@/components/ui/page-header';
import React from 'react';

import { Wallet } from 'lucide-react';
import Layout from '@/components/Layout';
import CashierTab from '@/components/pms/CashierTab';

export default function CashierWorkspace({ user, tenant, onLogout }) {
  return (
    <Layout user={user} tenant={tenant} onLogout={onLogout} currentModule="cashier_workspace">
      <div className="space-y-4 p-4 sm:p-6">
        <PageHeader icon={Wallet} title="Kasa" subtitle="Tahsilat ve folyo kasa işlemleri" className="mb-0" />
        <CashierTab user={user} />
      </div>
    </Layout>
  );
}
