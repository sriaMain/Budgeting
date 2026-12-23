import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import toast from 'react-hot-toast';
import { AppShell } from '../../components/AppShell';
import { StatusBadge } from '../../components/StatusBadge';
import { Tabs, type TabItem } from '../../components/Tabs';
import { DataTable, type Column } from '../../components/ReusableTable';
import { ApprovalDrawer } from '../../components/ApprovalDrawer';
import { RequestInfoModal } from '../../components/RequestInfoModal';
import * as api from '../../services/vendorOnboarding';
import { formatDate } from '../../utils/date';
import type {
  VendorOnboardingDetail,
  VendorOnboardingChoices,
  VendorApprovalHistoryEvent,
  RequestChangesPayload,
} from '../../types/vendorOnboarding.types';
import { vendorOnboarding, vendorStatusLabel } from './components/vendorDisplay';
import { showDecisionEmailToast } from './components/emailToast';

type QueueTab = 'pending' | 'approved' | 'rejected';

const TABS: TabItem[] = [
  { key: 'pending', label: 'Pending Approval' },
  { key: 'approved', label: 'Approved' },
  { key: 'rejected', label: 'Rejected' },
];

const EMPTY_MESSAGE: Record<QueueTab, string> = {
  pending: 'There are no vendor registrations awaiting your approval right now.',
  approved: 'No vendors have been approved yet.',
  rejected: 'No vendor registrations have been rejected.',
};

/** API error -> one readable line (approval blockers are listed under `missing`). */
const errorText = (err: unknown, fallback: string) => {
  const data = (err as { response?: { data?: { error?: string; reason?: string[]; missing?: string[] } } })?.response?.data;
  const parts = [data?.reason?.[0] || data?.error || fallback, ...(data?.missing ?? []).slice(0, 3)];
  return parts.join(' ');
};

const VendorApprovalQueuePage: React.FC = () => {
  const navigate = useNavigate();
  const [tab, setTab] = useState<QueueTab>('pending');
  const [vendors, setVendors] = useState<VendorOnboardingDetail[]>([]);
  const [choices, setChoices] = useState<VendorOnboardingChoices | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [activeVendor, setActiveVendor] = useState<VendorOnboardingDetail | null>(null);
  const [activeHistory, setActiveHistory] = useState<VendorApprovalHistoryEvent[]>([]);
  const [requestTarget, setRequestTarget] = useState<VendorOnboardingDetail | null>(null);

  // Callers set `loading` first (it starts true for the initial load).
  const fetchQueue = async (which: QueueTab = tab) => {
    try {
      const data = await api.listApprovalQueue(which === 'pending' ? undefined : which);
      setVendors(data);
      setError(null);
    } catch (err) {
      console.error('Loading the approval queue failed', (err as { response?: { status?: number } })?.response?.status);
      setError('Could not load the approval queue.');
    } finally {
      setLoading(false);
    }
  };

  // Initial load (Pending tab); state is only set in the promise callbacks.
  useEffect(() => {
    api.listApprovalQueue()
      .then((data) => { setVendors(data); setError(null); })
      .catch(() => setError('Could not load the approval queue.'))
      .finally(() => setLoading(false));
    api.getChoices().then(setChoices).catch(() => {});
  }, []);

  const changeTab = (key: QueueTab) => {
    setTab(key);
    setLoading(true);
    void fetchQueue(key);
  };

  const reload = () => {
    setLoading(true);
    void fetchQueue();
  };

  const openDrawer = async (vendor: VendorOnboardingDetail) => {
    setActiveVendor(vendor);
    setActiveHistory([]);
    try {
      setActiveHistory(await api.getApprovalHistory(vendor.id));
    } catch {
      // History is best-effort inside the drawer; the decision still works without it.
    }
  };

  const decided = (vendor: VendorOnboardingDetail) => setVendors((prev) => prev.filter((v) => v.id !== vendor.id));

  const handleApprove = async (comments: string) => {
    if (!activeVendor) return;
    try {
      const result = await api.approveVendor(activeVendor.id, comments);
      if (result.status === 'approved') {
        showDecisionEmailToast(result.notification_email, 'Vendor approved successfully.', 'approval notification');
      } else {
        toast.success('Approved at this level - sent to the next approver.');
      }
      decided(activeVendor);
    } catch (err) {
      toast.error(errorText(err, 'Could not approve the vendor.'), { duration: 7000 });
      throw err;
    }
  };

  const handleReject = async (reason: string) => {
    if (!activeVendor) return;
    try {
      const result = await api.rejectVendor(activeVendor.id, reason.trim());
      showDecisionEmailToast(result.notification_email, `${activeVendor.name} rejected.`, 'rejection');
      decided(activeVendor);
    } catch (err) {
      toast.error(errorText(err, 'Could not reject the vendor.'));
      throw err;
    }
  };

  const handleRequestChanges = async (payload: RequestChangesPayload) => {
    if (!requestTarget) return;
    const result = await api.requestVendorChanges(requestTarget.id, payload);
    showDecisionEmailToast(result.notification_email, 'Additional information requested.', 'request');
    setRequestTarget(null);
    reload();
  };

  const handleResend = async (vendor: VendorOnboardingDetail) => {
    try {
      const result = await api.resendInvite(vendor.id);
      if (result.email_status === 'failed') {
        toast.error(api.invitationEmailFailedMessage(vendor.email, result.email_error), { duration: 10000 });
        return;
      }
      toast.success(`New registration link sent to ${vendor.email}. The vendor can correct and resubmit.`);
      decided(vendor);
    } catch (err) {
      toast.error(errorText(err, 'Could not resend the invitation.'));
    }
  };

  const baseColumns: Column<VendorOnboardingDetail>[] = [
    {
      header: 'Vendor',
      accessor: (v) => (
        <div>
          <p className="font-medium text-gray-900 dark:text-gray-100">{v.contact_person_name || v.name}</p>
          <p className="text-xs text-gray-500 dark:text-gray-400">{v.vendor_reference_no ?? '—'}</p>
        </div>
      ),
    },
    { header: 'Type', accessor: (v) => v.vendor_type_display || '—' },
    { header: 'Email', accessor: (v) => <span className="break-all">{v.email || '—'}</span> },
    { header: 'Company', accessor: (v) => v.name || '—' },
    { header: 'Submitted', accessor: (v) => (v.submitted_at ? formatDate(v.submitted_at) : '—') },
    {
      header: 'Completion',
      accessor: (v) => {
        const pct = vendorOnboarding(v).percent;
        return (
          <div className="flex items-center gap-2 min-w-[90px]">
            <div className="h-1.5 w-14 bg-gray-100 rounded-full overflow-hidden dark:bg-gray-800">
              <div className="h-full bg-blue-600 rounded-full dark:bg-violet-500" style={{ width: `${pct}%` }} />
            </div>
            <span className="text-xs text-gray-600 dark:text-gray-300">{pct}%</span>
          </div>
        );
      },
    },
    { header: 'Status', accessor: (v) => <StatusBadge status={v.status} label={vendorStatusLabel(v)} /> },
  ];

  const viewButton = (v: VendorOnboardingDetail) => (
    <button
      type="button"
      onClick={() => navigate(`/vendors/${v.id}`)}
      className="px-3 py-1.5 rounded-lg text-xs font-medium border border-gray-300 text-gray-700 hover:bg-gray-50 transition-colors dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
      title="Review every section: details, KYC, address, banking, commercials and documents"
    >
      Review details
    </button>
  );

  const columnsByTab: Record<QueueTab, Column<VendorOnboardingDetail>[]> = {
    pending: [
      ...baseColumns,
      {
        header: '',
        className: 'text-right',
        accessor: (v) => (
          <div className="flex items-center justify-end gap-2" onClick={(e) => e.stopPropagation()}>
            {viewButton(v)}
            <button
              type="button"
              onClick={() => setRequestTarget(v)}
              className="px-3 py-1.5 rounded-lg text-xs font-medium border border-amber-600 text-amber-700 hover:bg-amber-50 transition-colors dark:text-amber-400 dark:hover:bg-amber-500/10"
            >
              Request changes
            </button>
            <button
              type="button"
              onClick={() => openDrawer(v)}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-navy-900 text-white hover:bg-navy-800 transition-colors"
            >
              Approve / Reject
            </button>
          </div>
        ),
      },
    ],
    approved: [
      ...baseColumns,
      {
        header: 'Approved',
        accessor: (v) => (
          <div className="text-xs">
            <p className="text-gray-900 dark:text-gray-100">{v.approved_at ? formatDate(v.approved_at) : '—'}</p>
            <p className="text-gray-500 dark:text-gray-400">{v.approved_by_name || ''}</p>
          </div>
        ),
      },
      { header: '', className: 'text-right', accessor: (v) => <div onClick={(e) => e.stopPropagation()}>{viewButton(v)}</div> },
    ],
    rejected: [
      ...baseColumns,
      {
        header: 'Rejected',
        accessor: (v) => (
          <div className="text-xs max-w-xs">
            <p className="text-gray-900 dark:text-gray-100">
              {v.rejected_at ? formatDate(v.rejected_at) : '—'}{v.rejected_by_name ? ` · ${v.rejected_by_name}` : ''}
            </p>
            <p className="text-gray-500 line-clamp-2 dark:text-gray-400" title={v.rejection_reason}>{v.rejection_reason || ''}</p>
          </div>
        ),
      },
      {
        header: '',
        className: 'text-right',
        accessor: (v) => (
          <div className="flex items-center justify-end gap-2" onClick={(e) => e.stopPropagation()}>
            {viewButton(v)}
            {v.permissions?.send_email && v.email && (
              <button
                type="button"
                onClick={() => handleResend(v)}
                className="px-3 py-1.5 rounded-lg text-xs font-medium border border-blue-600 text-blue-700 hover:bg-blue-50 transition-colors dark:border-violet-500 dark:text-violet-300 dark:hover:bg-violet-500/10"
                title="Email a new link so the vendor can correct and resubmit"
              >
                Resend invitation
              </button>
            )}
          </div>
        ),
      },
    ],
  };

  return (
    <AppShell breadcrumb="Administration" title="Approval workbench">
      <div className="space-y-6">
        <p className="text-sm text-gray-600 dark:text-gray-300">
          Vendor registrations awaiting your decision, and the ones already approved or rejected.
        </p>

        <Tabs tabs={TABS} active={tab} onChange={(key) => changeTab(key as QueueTab)} />

        <DataTable
          data={vendors}
          columns={columnsByTab[tab]}
          keyField="id"
          isLoading={loading}
          error={error}
          onRetry={reload}
          emptyMessage={EMPTY_MESSAGE[tab]}
          onRowClick={(v) => (tab === 'pending' ? openDrawer(v) : navigate(`/vendors/${v.id}`))}
        />
      </div>

      {activeVendor && (
        <ApprovalDrawer
          isOpen={Boolean(activeVendor)}
          onClose={() => setActiveVendor(null)}
          title={activeVendor.name}
          summary={[activeVendor.vendor_type_display, activeVendor.vendor_reference_no, activeVendor.email].filter(Boolean).join(' · ')}
          impact="Approving emails the vendor that their registration is approved. Rejecting requires a reason, which is emailed to the vendor. Use Review details for every section."
          historyEvents={activeHistory}
          onApprove={handleApprove}
          onReject={activeVendor.permissions?.reject === false ? undefined : handleReject}
          rejectDisabledReason="You are not the approver for this vendor's current stage."
          requireCommentFor={['reject']}
          confirmApprove={{
            title: 'Approve this vendor?',
            message: <>Approve <strong>{activeVendor.name}</strong>? Their status changes to Approved, the approval is recorded under your name, and the vendor is emailed that their registration is approved.</>,
          }}
        />
      )}

      <RequestInfoModal
        isOpen={Boolean(requestTarget)}
        onClose={() => setRequestTarget(null)}
        onSubmit={handleRequestChanges}
        sectionOptions={choices?.change_request_sections || []}
      />
    </AppShell>
  );
};

export default VendorApprovalQueuePage;
