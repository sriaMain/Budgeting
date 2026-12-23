import toast from 'react-hot-toast';
import { decisionEmailToast } from '../../../services/vendorOnboarding';
import type { NotificationEmailOutcome } from '../../../types/vendorOnboarding.types';

/** Toast for an approve / reject / request-changes result that says what really happened to the
 * vendor's email: success only when the mail server accepted it, a lasting warning when it failed. */
export const showDecisionEmailToast = (
  outcome: NotificationEmailOutcome | undefined,
  done: string,
  emailWord?: string,
) => {
  const { kind, text } = decisionEmailToast(outcome, done, emailWord);
  if (kind === 'success') toast.success(text);
  else toast(text, { icon: '⚠️', duration: 9000 });
};
