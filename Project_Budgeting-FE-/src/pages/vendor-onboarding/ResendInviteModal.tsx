import React, { useState } from 'react';
import { Modal } from '../../components/Modal';
import { Button } from '../../components/Button';

interface ResendInviteModalProps {
  isOpen: boolean;
  vendorName: string;
  currentEmail: string;
  onClose: () => void;
  /** Resends to `email` - the same address, or a corrected one (the server updates the vendor). */
  onSend: (email: string) => Promise<void>;
}

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/**
 * "Resend Invitation": confirms the address before a new link is emailed, so a mistyped address
 * (e.g. one Gmail bounced as "Address not found") can be corrected first. The old link stops
 * working once the new one is issued.
 */
export const ResendInviteModal: React.FC<ResendInviteModalProps> = ({ isOpen, vendorName, currentEmail, onClose, onSend }) => {
  const [email, setEmail] = useState(currentEmail);
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);

  const send = async () => {
    const value = email.trim();
    if (!EMAIL_PATTERN.test(value)) {
      setError('Enter a valid email address.');
      return;
    }
    setSending(true);
    try {
      await onSend(value);
    } catch (err) {
      const data = (err as { response?: { data?: { email?: string[]; error?: string } } })?.response?.data;
      setError(data?.email?.[0] || data?.error || 'The invitation could not be resent.');
    } finally {
      setSending(false);
    }
  };

  const changed = email.trim().toLowerCase() !== currentEmail.trim().toLowerCase();

  return (
    <Modal
      isOpen={isOpen}
      onClose={sending ? () => {} : onClose}
      title="Resend invitation"
      size="md"
      footer={
        <>
          <Button variant="secondary" className="!w-auto px-6" onClick={onClose} disabled={sending}>Cancel</Button>
          <Button className="!w-auto px-6" onClick={() => void send()} isLoading={sending}>
            {changed ? 'Update email & resend' : 'Resend invitation'}
          </Button>
        </>
      }
    >
      <p className="mb-3 text-sm text-gray-600 dark:text-gray-300">
        A new onboarding link is emailed to <strong>{vendorName}</strong>; the previous link stops working.
        If the last email bounced (for example "Address not found"), correct the address below.
      </p>
      <label htmlFor="resend-invite-email" className="mb-1.5 block text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400">
        Vendor email <span className="text-red-600">*</span>
      </label>
      <input
        id="resend-invite-email"
        type="email"
        autoComplete="off"
        value={email}
        onChange={(e) => { setEmail(e.target.value); setError(''); }}
        onKeyDown={(e) => { if (e.key === 'Enter') void send(); }}
        aria-invalid={!!error}
        aria-describedby={error ? 'resend-invite-email-error' : undefined}
        className={`w-full rounded-lg bg-input-bg px-4 py-2.5 text-gray-900 focus:outline-none focus:ring-2 focus:ring-brand-800 dark:bg-gray-800 dark:text-gray-100 dark:focus:ring-violet-500 ${error ? 'ring-2 ring-red-500' : ''}`}
      />
      {error && <p id="resend-invite-email-error" className="mt-1.5 text-sm text-red-600 dark:text-red-400">{error}</p>}
    </Modal>
  );
};
