import axiosInstance from "../utils/axiosInstance";
import { documentFormData, uploadProgressHandler } from "./vendorOnboardingPublic";
import type {
  VendorOnboardingChoices,
  VendorOnboardingDetail,
  VendorOnboardingProfile,
  VendorKYC,
  VendorBankDetail,
  VendorProcurementDetail,
  VendorDocument,
  VendorApprovalHistoryEvent,
  VendorApprovalWorkflowConfig,
  VendorListFilters,
  VendorRequestSummary,
  VendorSubmissionVersion,
  RaiseVendorRequestPayload,
  RequestChangesPayload,
  VendorReview,
  VendorAuditLogEntry,
  VendorSectionsPayload,
  VendorDocumentUploadOptions,
  InviteVendorPayload,
  EmailDelivery,
  NotificationEmailOutcome,
  VendorEmailHistoryEntry,
} from "../types/vendorOnboarding.types";

const BASE = "/vendor-onboarding";

export const getChoices = async (): Promise<VendorOnboardingChoices> => {
  const res = await axiosInstance.get(`${BASE}/choices/`);
  return res.data;
};

export const getSummary = async (): Promise<VendorRequestSummary> => {
  const res = await axiosInstance.get(`${BASE}/summary/`);
  return res.data;
};

export const listVendors = async (filters: VendorListFilters = {}): Promise<VendorOnboardingDetail[]> => {
  const params = Object.fromEntries(Object.entries(filters).filter(([, v]) => v !== undefined && v !== ""));
  const res = await axiosInstance.get(`${BASE}/vendors/`, { params });
  return res.data;
};

export const getVendor = async (id: number): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/`);
  return res.data;
};

export const raiseVendorRequest = async (payload: RaiseVendorRequestPayload): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/raise/`, payload);
  return res.data;
};

export const inviteVendor = async (
  payload: InviteVendorPayload
): Promise<VendorOnboardingDetail & { email_delivery: EmailDelivery; email_error?: string }> => {
  const res = await axiosInstance.post(`${BASE}/vendors/invite/`, payload);
  return res.data;
};

/** Rotates the link and re-sends the invitation (re-opens a rejected vendor for resubmission). */
/** Issues a new link (the old one stops working) and emails it. Pass `email` to correct the
 * vendor's address first - the server validates it and saves it on the vendor. */
export const resendInvite = async (
  id: number,
  email?: string,
): Promise<{ detail: string; email_status: EmailDelivery; email_error?: string; email?: string; email_changed?: boolean }> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/resend-invite/`, email ? { email } : {});
  return res.data;
};

/** Toast text for an invitation email the server could not deliver. `reason` is the backend's
 * safe explanation (e.g. "The mail server rejected the sending account's sign-in ...") - it never
 * contains credentials or the invitation link. */
export const invitationEmailFailedMessage = (email: string | null | undefined, reason?: string, prefix = '') => {
  const target = email ? ` to ${email}` : '';
  const why = reason ? ` Reason: ${reason}.` : ' Check the email settings.';
  return `${prefix}The invitation email${target} could not be sent.${why} Once fixed, use Resend Invitation.`;
};

export const rejectVendor = async (id: number, reason: string): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/reject/`, { reason });
  return res.data;
};

export const archiveVendor = async (id: number): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/archive/`);
  return res.data;
};

export const unarchiveVendor = async (id: number): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/unarchive/`);
  return res.data;
};

export const createDraft = async (data: { name?: string; first_name?: string; middle_name?: string; last_name?: string; vendor_type?: string; email?: string; phone?: string }) => {
  const res = await axiosInstance.post(`${BASE}/vendors/`, data);
  return res.data as VendorOnboardingDetail;
};

/** Creates the vendor (as a draft) and saves its first wizard sections in one request. */
export const createVendorWithSections = async (payload: VendorSectionsPayload & { identity: Record<string, unknown> }): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/`, payload);
  return res.data;
};

/** The wizard's save: every section sent is validated first and all are saved together. Returns the full detail. */
export const saveSections = async (id: number, payload: VendorSectionsPayload): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.patch(`${BASE}/vendors/${id}/sections/`, payload);
  return res.data;
};

export const patchDraft = async (id: number, data: Partial<{ name: string; first_name: string; middle_name: string; last_name: string; vendor_type: string; email: string; phone: string; last_saved_step: number }>) => {
  const res = await axiosInstance.patch(`${BASE}/vendors/${id}/`, data);
  return res.data as VendorOnboardingDetail;
};

export const deleteVendor = async (id: number) => {
  await axiosInstance.delete(`${BASE}/vendors/${id}/`);
};

export const patchProfile = async (id: number, data: Partial<VendorOnboardingProfile>) => {
  const res = await axiosInstance.patch(`${BASE}/vendors/${id}/profile/`, data);
  return res.data as VendorOnboardingProfile;
};

export const patchKYC = async (id: number, data: Partial<VendorKYC>) => {
  const res = await axiosInstance.patch(`${BASE}/vendors/${id}/kyc/`, data);
  return res.data as VendorKYC;
};

export const patchBankDetail = async (id: number, data: Partial<VendorBankDetail>) => {
  const res = await axiosInstance.patch(`${BASE}/vendors/${id}/bank-detail/`, data);
  return res.data as VendorBankDetail;
};

export const getUnmaskedBankDetail = async (id: number): Promise<VendorBankDetail> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/bank-detail/unmasked/`);
  return res.data;
};

export const patchProcurementDetail = async (id: number, data: Partial<VendorProcurementDetail>) => {
  const res = await axiosInstance.patch(`${BASE}/vendors/${id}/procurement-detail/`, data);
  return res.data as VendorProcurementDetail;
};

export const listDocuments = async (id: number): Promise<VendorDocument[]> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/documents/`);
  return res.data;
};

export const uploadDocument = async (id: number, category: string, file: File, opts: VendorDocumentUploadOptions = {}): Promise<VendorDocument> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/documents/`, documentFormData(category, file, opts), {
    onUploadProgress: uploadProgressHandler(opts),
  });
  return res.data;
};

export const deleteDocument = async (id: number, docId: number) => {
  await axiosInstance.delete(`${BASE}/vendors/${id}/documents/${docId}/`);
};

export const downloadDocument = async (id: number, docId: number): Promise<{ file_name: string; download_url: string }> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/documents/${docId}/download/`);
  return res.data;
};

export const submitForApproval = async (id: number): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/submit/`);
  return res.data;
};

export const getSubmissionVersions = async (id: number): Promise<VendorSubmissionVersion[]> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/versions/`);
  return res.data;
};

/** Pending (default): awaiting the user's approval. 'approved' / 'rejected': decided vendors. */
export const listApprovalQueue = async (status?: 'approved' | 'rejected'): Promise<VendorOnboardingDetail[]> => {
  const res = await axiosInstance.get(`${BASE}/approvals/queue/`, { params: status ? { status } : undefined });
  return res.data;
};

export const approveVendor = async (id: number, comments = ""): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/approve/`, { comments });
  return res.data;
};

/** Sends the approval email to an approved vendor again (vendor only; once a minute). A failed
 * send comes back as an error (502) with notification_email.status 'failed'. */
export const resendApprovalEmail = async (id: number): Promise<{ message: string; notification_email: NotificationEmailOutcome }> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/resend-approval-email/`);
  return res.data;
};

export const getEmailHistory = async (id: number): Promise<VendorEmailHistoryEntry[]> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/email-history/`);
  return res.data;
};

/** The admin toast for a decision email's real outcome. Never claims an email went out unless
 * the mail server accepted it. */
export const decisionEmailToast = (
  outcome: NotificationEmailOutcome | undefined,
  done: string,
  emailWord = 'notification',
): { kind: 'success' | 'warning'; text: string } => {
  switch (outcome?.status) {
    case 'sent':
      return { kind: 'success', text: `${done} The vendor has been emailed.` };
    case 'failed':
      return { kind: 'warning', text: `${done.replace(/\.$/, '')}, but the ${emailWord} email could not be sent. Please retry sending the email.` };
    case 'not_sent':
      return { kind: 'warning', text: `${done} No email was sent - the vendor has no email address.` };
    case 'queued':
      return { kind: 'success', text: `${done} The ${emailWord} email is being sent.` };
    default:
      return { kind: 'success', text: done };
  }
};

export const requestVendorChanges = async (
  id: number,
  payload: RequestChangesPayload
): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/request-changes/`, payload);
  return res.data;
};

export const getApprovalHistory = async (id: number): Promise<VendorApprovalHistoryEvent[]> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/approval-history/`);
  return res.data;
};

export const listApprovalConfigs = async (): Promise<VendorApprovalWorkflowConfig[]> => {
  const res = await axiosInstance.get(`${BASE}/approval-config/`);
  return res.data;
};

export const createApprovalConfig = async (data: Partial<VendorApprovalWorkflowConfig>) => {
  const res = await axiosInstance.post(`${BASE}/approval-config/`, data);
  return res.data as VendorApprovalWorkflowConfig;
};

export const updateApprovalConfig = async (id: number, data: Partial<VendorApprovalWorkflowConfig>) => {
  const res = await axiosInstance.put(`${BASE}/approval-config/${id}/`, data);
  return res.data as VendorApprovalWorkflowConfig;
};

export const deleteApprovalConfig = async (id: number) => {
  await axiosInstance.delete(`${BASE}/approval-config/${id}/`);
};

export const createApprovalLevel = async (configId: number, data: { level_order: number; name: string; approver_role?: number; approver_user?: number }) => {
  const res = await axiosInstance.post(`${BASE}/approval-config/${configId}/levels/`, data);
  return res.data;
};

export const updateApprovalLevel = async (configId: number, levelId: number, data: Partial<{ level_order: number; name: string; approver_role: number | null; approver_user: number | null }>) => {
  const res = await axiosInstance.put(`${BASE}/approval-config/${configId}/levels/${levelId}/`, data);
  return res.data;
};

export const deleteApprovalLevel = async (configId: number, levelId: number) => {
  await axiosInstance.delete(`${BASE}/approval-config/${configId}/levels/${levelId}/`);
};

/** Internal reviewer update of KYC status / risk / bank verification (vendor.verify). */
export const reviewVendor = async (id: number, data: Partial<VendorReview>): Promise<VendorOnboardingDetail> => {
  const res = await axiosInstance.patch(`${BASE}/vendors/${id}/review/`, data);
  return res.data;
};

/** Marks a document Under Review / Verified / Rejected - rejection requires remarks. */
export const verifyDocument = async (
  id: number,
  docId: number,
  status: "under_review" | "verified" | "rejected",
  remarks = ""
): Promise<VendorDocument> => {
  const res = await axiosInstance.post(`${BASE}/vendors/${id}/documents/${docId}/verify/`, { status, remarks });
  return res.data;
};

export const getAuditLogs = async (id: number): Promise<VendorAuditLogEntry[]> => {
  const res = await axiosInstance.get(`${BASE}/vendors/${id}/audit-logs/`);
  return res.data;
};
