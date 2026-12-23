import React, { useState } from 'react';
import toast from 'react-hot-toast';
import { Modal } from '../../components/Modal';
import { Button } from '../../components/Button';
import { InputField } from '../../components/InputField';
import { ModalFormFields } from '../../components/fieldDensity';
import {
  ERROR_TEXT_CLASS,
  INPUT_ERROR_CLASS,
  MODAL_LABEL_CLASS,
  MODAL_TEXTAREA_CLASS,
} from '../../components/onboarding/fieldStyles';
import * as api from '../../services/vendorOnboarding';
import { parseApiErrors } from '../../utils/parseApiErrors';
import type { InviteVendorPayload, VendorOnboardingDetail } from '../../types/vendorOnboarding.types';
import type { FormErrors } from '../../types';

interface InviteVendorModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** Called with the new vendor request once it is created (even if the email failed). */
  onInvited: (vendor: VendorOnboardingDetail) => void;
}

const EMPTY: InviteVendorPayload = { vendor_name: '', email: '', company_name: '', message: '' };
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const MESSAGE_LIMIT = 2000;

/** Same checks the server makes, so obvious mistakes are caught before the request. */
const validate = (v: InviteVendorPayload): FormErrors => {
  const errors: FormErrors = {};
  if (!v.vendor_name.trim()) errors.vendor_name = 'Enter the vendor name.';
  if (!v.email.trim()) errors.email = 'Enter the vendor email.';
  else if (!EMAIL_RE.test(v.email.trim())) errors.email = 'Enter a valid email address.';
  if (v.message.length > MESSAGE_LIMIT) errors.message = `Keep the message under ${MESSAGE_LIMIT} characters.`;
  return errors;
};

export const InviteVendorModal: React.FC<InviteVendorModalProps> = ({ isOpen, onClose, onInvited }) => {
  const [values, setValues] = useState<InviteVendorPayload>(EMPTY);
  const [errors, setErrors] = useState<FormErrors>({});
  const [isSubmitting, setIsSubmitting] = useState(false);

  const set = (field: keyof InviteVendorPayload) =>
    (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      setValues((v) => ({ ...v, [field]: e.target.value }));
      if (errors[field]) setErrors((prev) => ({ ...prev, [field]: '' }));
    };

  const handleClose = () => {
    setValues(EMPTY);
    setErrors({});
    onClose();
  };

  const handleSubmit = async () => {
    const found = validate(values);
    if (Object.values(found).some(Boolean)) {
      setErrors(found);
      return;
    }
    setIsSubmitting(true);
    setErrors({});
    try {
      const vendor = await api.inviteVendor({ ...values, email: values.email.trim() });
      // Report what actually happened to the email - the request is created either way.
      if (vendor.email_delivery === 'failed') {
        toast.error(
          api.invitationEmailFailedMessage(vendor.email, vendor.email_error, 'The vendor request was created, but '),
          { duration: 10000 }
        );
      } else if (vendor.email_delivery === 'queued') {
        toast.success(`Invitation queued for ${vendor.email}.`);
      } else {
        toast.success(`Invitation sent successfully to ${vendor.email}.`);
      }
      handleClose();
      onInvited(vendor);
    } catch (err) {
      const parsed = parseApiErrors(err);
      setErrors(parsed);
      toast.error(parsed.general || 'Failed to send the invitation.');
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title="Invite Vendor"
      size="lg-narrow"
      footer={
        <>
          <Button variant="secondary" className="!w-auto px-6" onClick={handleClose} disabled={isSubmitting}>
            Cancel
          </Button>
          <Button className="!w-auto px-6" onClick={handleSubmit} isLoading={isSubmitting}>
            Send Invitation
          </Button>
        </>
      }
    >
      <ModalFormFields>
        <div className="space-y-5">
          <p className="text-sm leading-6 text-gray-600 dark:text-gray-400">
            Email the vendor a secure registration link. They complete their own details, KYC, banking and documents,
            then submit for your approval.
          </p>
          <InputField
            label="Vendor Name *"
            placeholder="Contact person's full name"
            value={values.vendor_name}
            onChange={set('vendor_name')}
            error={errors.vendor_name}
            autoComplete="off"
          />
          <InputField
            label="Vendor Email *"
            type="email"
            placeholder="name@vendor.com"
            value={values.email}
            onChange={set('email')}
            error={errors.email}
            autoComplete="off"
          />
          <InputField
            label="Company Name"
            placeholder="Registered business name (optional)"
            value={values.company_name}
            onChange={set('company_name')}
            error={errors.company_name}
            autoComplete="off"
          />
          <div>
            <label htmlFor="invite-vendor-message" className={MODAL_LABEL_CLASS}>
              Message
            </label>
            <textarea
              id="invite-vendor-message"
              rows={4}
              maxLength={MESSAGE_LIMIT}
              value={values.message}
              onChange={set('message')}
              placeholder="Optional note included in the invitation email"
              aria-invalid={!!errors.message}
              aria-describedby={errors.message ? 'invite-vendor-message-error' : undefined}
              className={`${MODAL_TEXTAREA_CLASS} ${errors.message ? INPUT_ERROR_CLASS : ''}`}
            />
            {errors.message && (
              <p id="invite-vendor-message-error" className={ERROR_TEXT_CLASS} role="alert">{errors.message}</p>
            )}
          </div>
        </div>
      </ModalFormFields>
    </Modal>
  );
};
