import { formatDateTime as toDMYTime } from '../../../utils/date';
import React, { useEffect, useState } from 'react';
import { Check, X, Mail, Loader2, ShieldCheck, MessageSquareWarning, History, Ban } from 'lucide-react';
import { ConfirmDialog } from '../../../components/ConfirmDialog';
import { Modal } from '../../../components/Modal';
import { Button } from '../../../components/Button';
import { RequestInfoModal } from '../../../components/RequestInfoModal';
import * as api from '../../../services/vendorOnboarding';
import type { VendorAuditLogEntry, VendorOnboardingChoices } from '../../../types/vendorOnboarding.types';
import type { VendorWizard } from './useVendorWizard';
import { UNDER_REVIEW_VENDOR_STATUSES, VENDOR_WIZARD_STEPS, wizardStepForServerStep } from './vendorSteps';

/** Admin part of Review & Submit: approval checklist, onboarding email, approve / request changes
 * (current approver only) and the audit history. */
export const VendorApprovalStep: React.FC<{ wiz: VendorWizard }> = ({ wiz }) => {
  const vendor = wiz.adminRecord;
  const [history, setHistory] = useState<VendorAuditLogEntry[] | null>(null);
  const [confirmApprove, setConfirmApprove] = useState(false);
  const [requestChangesOpen, setRequestChangesOpen] = useState(false);
  const [approveBlockers, setApproveBlockers] = useState<string[] | null>(null);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState('');
  const [rejectError, setRejectError] = useState('');
  const vendorKey = vendor ? `${vendor.id}:${vendor.updated_at}:${vendor.status}` : '';

  useEffect(() => {
    if (!vendor) return;
    let cancelled = false;
    api.getAuditLogs(vendor.id)
      .then((logs) => { if (!cancelled) setHistory(logs); })
      .catch(() => { if (!cancelled) setHistory([]); });
    return () => {
      cancelled = true;
    };
    // vendorKey changes whenever the record is saved / reviewed / moved through the workflow.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [vendorKey]);

  if (!vendor) {
    return <p className="text-sm text-gray-500 dark:text-gray-400">Save the vendor first - the approval checklist appears once it exists.</p>;
  }

  const perms = vendor.permissions;
  const approvalIssues = wiz.approvalIssues;
  const underReview = UNDER_REVIEW_VENDOR_STATUSES.includes(vendor.status);
  const approvalReady = wiz.submissionIssues.length === 0 && approvalIssues.length === 0;
  const email = vendor.email_status;
  const checklist: [string, boolean][] = [
    ['All onboarding steps complete', wiz.submissionIssues.length === 0],
    ['Required documents verified', !approvalIssues.some((i) => i.key.startsWith('document_'))],
    ['No open change requests', !approvalIssues.some((i) => i.key === 'change_requests')],
  ];

  const approve = async () => {
    setApproveBlockers(null);
    const blockers = await wiz.approve('');
    if (blockers) setApproveBlockers(blockers);
    setConfirmApprove(false);
  };

  const closeReject = () => {
    if (wiz.busy === 'reject') return;
    setRejectOpen(false);
    setRejectReason('');
    setRejectError('');
  };

  const reject = async () => {
    if (!rejectReason.trim()) {
      setRejectError('Enter the reason - it is emailed to the vendor.');
      return;
    }
    if (await wiz.reject(rejectReason)) closeReject();
  };

  return (
    <div className="space-y-5">
      {vendor.status === 'rejected' && (
        <section className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm dark:border-red-500/30 dark:bg-red-500/10">
          <p className="font-semibold text-red-800 dark:text-red-300">
            Rejected{vendor.rejected_by_name ? ` by ${vendor.rejected_by_name}` : ''}{vendor.rejected_at ? ` on ${toDMYTime(vendor.rejected_at)}` : ''}
          </p>
          {vendor.rejection_reason && <p className="mt-1 whitespace-pre-line text-red-700 dark:text-red-300">{vendor.rejection_reason}</p>}
          <p className="mt-2 text-xs text-red-700/80 dark:text-red-300/80">Use "Resend link" below to let the vendor correct the details and resubmit.</p>
        </section>
      )}
      <section className="rounded-xl border border-gray-200 bg-white p-4 sm:p-5 dark:border-gray-800 dark:bg-gray-900">
        <h3 className="text-sm font-semibold text-gray-900 mb-3 dark:text-white">Approval checklist</h3>
        <ul className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          {checklist.map(([label, ok]) => (
            <li key={label} className="flex items-center gap-2 text-sm">
              {ok ? <Check className="w-4 h-4 text-green-600 dark:text-green-400" /> : <X className="w-4 h-4 text-gray-400" />}
              <span className={ok ? 'text-gray-900 dark:text-gray-100' : 'text-gray-500 dark:text-gray-400'}>{label}</span>
            </li>
          ))}
        </ul>
        {vendor.status === 'approved' ? (
          <p className="mt-4 rounded-lg border border-green-200 bg-green-50 p-3 text-sm font-semibold text-green-800 dark:border-green-500/30 dark:bg-green-500/10 dark:text-green-300">
            {vendor.approved_by_name ? `Vendor approved by ${vendor.approved_by_name}` : 'Vendor onboarding completed'}{vendor.approved_at ? ` on ${toDMYTime(vendor.approved_at)}` : ''} - available for Projects, Purchase Orders, Vendor Bills and Payments.
          </p>
        ) : (approvalIssues.length > 0 || approveBlockers) && (
          <div className="mt-4 rounded-lg border border-risk-600/40 bg-risk-50 p-3 dark:border-red-500/40 dark:bg-red-500/10">
            <p className="text-sm font-semibold text-risk-700 mb-1 dark:text-red-300">Before final approval:</p>
            <ul className="list-disc pl-5 text-sm space-y-0.5 text-risk-700 dark:text-red-300">
              {(approveBlockers ?? approvalIssues.map((i) => i.message)).map((m, idx) => {
                const issue = approveBlockers ? undefined : approvalIssues[idx];
                const step = issue ? VENDOR_WIZARD_STEPS.find((s) => s.key === wizardStepForServerStep(issue.step)) : undefined;
                return (
                  <li key={`${m}-${idx}`}>
                    {m}
                    {step && step.key !== 'review' && (
                      <> · <button type="button" className="underline" onClick={() => wiz.goTo(step.key)}>{step.title}</button></>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        {(underReview && (perms?.approve || perms?.request_changes)) && (
          <div className="mt-4 flex flex-wrap items-center justify-end gap-3">
            {perms?.reject && (
              <button
                type="button"
                onClick={() => setRejectOpen(true)}
                disabled={!!wiz.busy}
                className="flex items-center gap-2 px-4 py-2 rounded-lg border border-red-600 text-red-700 text-sm font-semibold hover:bg-red-50 disabled:opacity-50 dark:text-red-400 dark:hover:bg-red-500/10"
              >
                <Ban className="w-4 h-4" /> Reject
              </button>
            )}
            {perms?.request_changes && (
              <button
                type="button"
                onClick={() => setRequestChangesOpen(true)}
                disabled={!!wiz.busy}
                className="flex items-center gap-2 px-4 py-2 rounded-lg border border-amber-600 text-amber-700 text-sm font-semibold hover:bg-amber-50 disabled:opacity-50 dark:text-amber-400 dark:hover:bg-amber-500/10"
              >
                <MessageSquareWarning className="w-4 h-4" /> Request changes
              </button>
            )}
            {perms?.approve && (
              <button
                type="button"
                onClick={() => setConfirmApprove(true)}
                disabled={!!wiz.busy || !approvalReady}
                title={approvalReady ? undefined : 'Resolve the items listed above first'}
                className="flex items-center gap-2 px-4 py-2 rounded-lg bg-green-600 text-white text-sm font-semibold hover:bg-green-700 disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {wiz.busy === 'approve' ? <Loader2 className="w-4 h-4 animate-spin" /> : <ShieldCheck className="w-4 h-4" />} Approve vendor
              </button>
            )}
          </div>
        )}
        {underReview && !perms?.approve && (
          <p className="mt-3 text-sm text-gray-500 dark:text-gray-400">
            Submitted for review{vendor.current_approval_stage?.level_name ? ` · awaiting ${vendor.current_approval_stage.level_name}` : ''}.
          </p>
        )}
      </section>

      {vendor.status !== 'approved' && (
        <section className="rounded-xl border border-gray-200 bg-white p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 dark:border-gray-800 dark:bg-gray-900">
          <div className="text-sm min-w-0">
            <p className="font-semibold text-gray-900 dark:text-white">Vendor self-service link</p>
            <p className="text-gray-500 break-words dark:text-gray-400">
              {email?.status === 'sent' && `Sent to ${email.recipient} on ${toDMYTime(email.sent_at)}`}
              {email?.status === 'failed' && (
                <span className="text-risk-700 dark:text-red-300">
                  Failed to send to {email.recipient} - {email.error || 'check the email settings and try again'}
                </span>
              )}
              {(!email || email.status === 'not_sent') && (vendor.email ? `Not sent yet · will go to ${vendor.email}` : 'Add a contact email in Basic Information to send the secure onboarding link')}
            </p>
          </div>
          {perms?.send_email && (
            <button
              type="button"
              onClick={() => void wiz.sendInvite()}
              disabled={!!wiz.busy || !vendor.email}
              className="flex shrink-0 items-center justify-center gap-2 px-4 py-2 rounded-lg border border-blue-600 text-blue-700 text-sm font-semibold hover:bg-blue-50 disabled:opacity-50 dark:border-violet-500 dark:text-violet-300 dark:hover:bg-violet-500/10"
            >
              {wiz.busy === 'email' ? <Loader2 className="w-4 h-4 animate-spin" /> : <Mail className="w-4 h-4" />}
              {email?.status === 'sent' || email?.status === 'failed' ? 'Resend link' : 'Email onboarding link'}
            </button>
          )}
        </section>
      )}

      <details className="rounded-xl border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900">
        <summary className="flex cursor-pointer items-center gap-2 px-4 py-3 text-sm font-semibold text-gray-900 dark:text-white">
          <History className="w-4 h-4" /> Onboarding history
        </summary>
        <div className="px-4 pb-4">
          {history === null ? (
            <p className="text-sm text-gray-500 dark:text-gray-400">Loading history…</p>
          ) : history.length === 0 ? (
            <p className="text-sm text-gray-500 dark:text-gray-400">No activity recorded yet.</p>
          ) : (
            <ol className="space-y-3">
              {history.map((h) => (
                <li key={h.id} className="text-sm border-l-2 border-gray-200 pl-3 dark:border-gray-700">
                  <p className="font-medium text-gray-900 dark:text-gray-100">{h.action_display}</p>
                  <p className="text-xs text-gray-500 break-words dark:text-gray-400">
                    {h.performed_by_name || 'System'} &middot; {toDMYTime(h.created_at)}
                    {h.new_value && ` · ${h.new_value}`}
                  </p>
                  {h.remarks && <p className="text-xs italic text-gray-500 break-words dark:text-gray-400">{h.remarks}</p>}
                </li>
              ))}
            </ol>
          )}
        </div>
      </details>

      <ConfirmDialog
        isOpen={confirmApprove}
        onClose={() => (wiz.busy === 'approve' ? undefined : setConfirmApprove(false))}
        onConfirm={approve}
        title="Approve vendor"
        message={<>Approve <strong>{vendor.name}</strong>? Once fully approved it becomes available for Projects, Purchase Orders, Vendor Bills and Payments.</>}
        confirmLabel="Approve vendor"
        danger={false}
      />
      <Modal
        isOpen={rejectOpen}
        onClose={closeReject}
        title="Reject vendor registration"
        size="md"
        footer={
          <>
            <Button variant="secondary" className="!w-auto px-6" onClick={closeReject} disabled={wiz.busy === 'reject'}>Cancel</Button>
            <Button variant="danger" className="!w-auto px-6" onClick={reject} isLoading={wiz.busy === 'reject'}>Reject vendor</Button>
          </>
        }
      >
        <p className="text-sm text-gray-600 mb-3 dark:text-gray-300">
          Reject <strong>{vendor.name}</strong>? The vendor is emailed this reason and can no longer edit the form. You can send a new link later to let them resubmit.
        </p>
        <label htmlFor="vendor-reject-reason" className="block text-xs font-semibold text-gray-500 uppercase tracking-wide mb-1.5 dark:text-gray-400">
          Reason <span className="text-red-600">*</span>
        </label>
        <textarea
          id="vendor-reject-reason"
          rows={4}
          maxLength={2000}
          value={rejectReason}
          onChange={(e) => { setRejectReason(e.target.value); setRejectError(''); }}
          aria-invalid={!!rejectError}
          className={`w-full px-4 py-2.5 bg-input-bg rounded-lg text-gray-900 focus:outline-none focus:ring-2 focus:ring-brand-800 dark:bg-gray-800 dark:text-gray-100 dark:focus:ring-violet-500 ${rejectError ? 'ring-2 ring-red-500' : ''}`}
        />
        {rejectError && <p className="mt-1.5 text-sm text-red-600 dark:text-red-400">{rejectError}</p>}
      </Modal>
      <RequestInfoModal
        isOpen={requestChangesOpen}
        onClose={() => setRequestChangesOpen(false)}
        onSubmit={wiz.requestChanges}
        sectionOptions={(wiz.choices as VendorOnboardingChoices | null)?.change_request_sections ?? []}
      />
    </div>
  );
};
