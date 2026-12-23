import React, { useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Edit3, Mail, Phone, Plus, Search, ShieldAlert, ShieldCheck, X } from 'lucide-react';
import { PocForm } from '../../components/AddPOCModal';
import { InputField } from '../../components/InputField';
import { DropdownField } from '../../components/onboarding/DropdownField';
import { FLOATING_MENU_Z, useAnchoredMenu } from '../../components/useAnchoredMenu';
import { Checkbox } from '../../components/Checkbox';
import { FormSection } from '../../components/onboarding/OnboardingWizard';
import { CountrySelect } from '../../components/onboarding/CountrySelect';
import { AddressFields } from '../../components/onboarding/AddressFields';
import { BankDetailsFields } from '../../components/onboarding/BankDetailsFields';
import { FieldShell } from '../../components/onboarding/FieldShell';
import { INPUT_CLASS } from '../../components/onboarding/fieldStyles';
import type { AddressValue } from '../../components/onboarding/addressForm';
import type { BankFormValue } from '../../components/onboarding/bankForm';
import type { CountryConfig } from '../../services/countries';
import { addressErrorsFrom, bankErrorsFrom, isIndianCountry, type ClientFormState, type FieldErrors } from './clientForm';
import {
  BANKING_VERIFICATION_STATUS_OPTIONS,
  BILLING_FREQUENCY_OPTIONS,
  CLIENT_TYPE_OPTIONS,
  CURRENCY_OPTIONS,
  INVOICE_REQUIREMENTS_OPTIONS,
  PAYMENT_TERMS_OPTIONS,
  type BankingVerificationStatus,
  type BillingFrequency,
  type ClientCurrency,
  type ClientType,
  type CompanyTag,
  type InvoiceRequirements,
  type PaymentTerms,
  type POC,
} from './clientTypes';

type SetField = <K extends keyof ClientFormState>(key: K, value: ClientFormState[K]) => void;

interface StepBaseProps {
  form: ClientFormState;
  errors: FieldErrors;
  readOnly: boolean;
  setField: SetField;
}

const Hint: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <p className="-mt-3.5 mb-5 text-xs text-gray-500 dark:text-gray-400">{children}</p>
);

const TEXTAREA_CLASS = `${INPUT_CLASS} min-h-[84px]`;

/* ------------------------------------------------------------------ */
/* 1. Basic information                                                */
/* ------------------------------------------------------------------ */

interface BasicStepProps extends StepBaseProps {
  tags: CompanyTag[];
  onCountryChange: (name: string) => void;
  currencyNotice: React.ReactNode;
  /** The Points of Contact section (<PointsOfContactSection>), shown between Client and Tags. */
  contacts?: React.ReactNode;
  /** "Other" tag: creates the tag (or finds an existing one with that name) and selects it. */
  onCreateTag: (name: string) => Promise<boolean>;
}

export const BasicStep: React.FC<BasicStepProps> = ({ form, errors, readOnly, setField, tags, onCountryChange, currencyNotice, contacts, onCreateTag }) => {
  const individual = form.client_type === 'individual';

  // Only a search box: matching business types appear as you type (case-insensitive); picked
  // ones show as removable chips. The full list is never shown at once.
  const [tagSearch, setTagSearch] = useState('');
  const query = tagSearch.trim().toLowerCase();
  const matchingTags = query ? tags.filter((t) => t.name.toLowerCase().includes(query)) : [];
  const selectedTags = tags.filter((t) => form.tags.includes(t.id));
  const pickTag = (id: number) => {
    if (!form.tags.includes(id)) setField('tags', [...form.tags, id]);
  };
  // Results float in a portal under the search box (above it when there's no room).
  const tagSearchRef = useRef<HTMLDivElement>(null);
  const { style: tagMenuStyle } = useAnchoredMenu(tagSearchRef, !!query, { preferredHeight: 240 });

  // "Other" tag: a free-text tag saved to the shared tag list, then selected for this client.
  const [otherOpen, setOtherOpen] = useState(false);
  const [otherName, setOtherName] = useState('');
  const [otherError, setOtherError] = useState('');
  const [savingTag, setSavingTag] = useState(false);
  const saveOtherTag = async () => {
    const name = otherName.trim();
    if (!name) {
      setOtherError('Type the tag name');
      return;
    }
    setSavingTag(true);
    const ok = await onCreateTag(name);
    setSavingTag(false);
    if (ok) {
      setOtherName('');
      setOtherError('');
      setOtherOpen(false);
      setTagSearch('');
    }
  };

  return (
    <div className="space-y-4">
      <FormSection title="Client identity" description="Legal identity, country and billing currency. Only the legal name is required here; the rest can be filled in later.">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
          <div className="md:col-span-2">
            <InputField
              id="client-company_name"
              label={individual ? 'Full legal name *' : 'Legal name *'}
              value={form.company_name}
              onChange={(e) => setField('company_name', e.target.value)}
              error={errors.company_name}
              disabled={readOnly}
              maxLength={255}
              placeholder={individual ? 'As on the government ID' : 'As registered, e.g. Acme Technologies Pvt Ltd'}
            />
          </div>
          <DropdownField
            id="client-client_type"
            label="Client type"
            options={CLIENT_TYPE_OPTIONS}
            value={form.client_type}
            onChange={(v) => setField('client_type', v as ClientType)}
            error={errors.client_type}
            disabled={readOnly}
          />
          <CountrySelect
            id="client-country"
            label="Country"
            value={form.country}
            onChange={(name) => onCountryChange(name)}
            error={errors.country}
            disabled={readOnly}
            showCurrency
          />
          <div>
            <DropdownField
              id="client-currency"
              label="Billing currency"
              options={CURRENCY_OPTIONS}
              value={form.currency}
              onChange={(v) => setField('currency', v as ClientCurrency)}
              error={errors.currency}
              disabled={readOnly}
            />
            {currencyNotice}
          </div>
        </div>
      </FormSection>

      {contacts}

      <FormSection
        title="Business information"
        description="Industry / business type (optional). Search and pick every type that applies, or choose Other to add one that's missing."
      >
        {selectedTags.length > 0 && (
          <div className="mb-3 flex flex-wrap gap-2" aria-label="Selected business types">
            {selectedTags.map((tag) => (
              <span
                key={tag.id}
                className="inline-flex items-center gap-1 rounded-full bg-blue-50 px-2.5 py-1 text-xs font-medium text-blue-700 dark:bg-blue-500/15 dark:text-blue-300"
              >
                {tag.name}
                {!readOnly && (
                  <button type="button" onClick={() => setField('tags', form.tags.filter((t) => t !== tag.id))} aria-label={`Remove ${tag.name}`} className="rounded-full hover:text-blue-900 dark:hover:text-blue-100">
                    <X className="w-3 h-3" />
                  </button>
                )}
              </span>
            ))}
          </div>
        )}
        {!readOnly && (
          <div className="relative max-w-md" ref={tagSearchRef}>
            <Search className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
            <input
              id="client-tag-search"
              type="search"
              role="combobox"
              aria-label="Search business types"
              aria-expanded={!!query}
              aria-controls="client-tag-results"
              autoComplete="off"
              value={tagSearch}
              onChange={(e) => setTagSearch(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setTagSearch('');
                if (e.key === 'Enter') {
                  e.preventDefault();
                  const first = matchingTags.find((t) => !form.tags.includes(t.id));
                  if (first) {
                    pickTag(first.id);
                    setTagSearch('');
                  }
                }
              }}
              placeholder="Search business types, e.g. web, chemicals, banking"
              className={`${INPUT_CLASS} pl-9`}
            />
            {query && createPortal(
              <div
                id="client-tag-results"
                role="listbox"
                aria-label="Matching business types"
                style={tagMenuStyle}
                className={`${FLOATING_MENU_Z} overflow-y-auto rounded-lg border border-gray-200 bg-white py-1 shadow-lg ring-1 ring-black/5 dark:border-gray-700 dark:bg-gray-900`}
              >
                {matchingTags.length === 0 ? (
                  <div className="px-3 py-2 text-sm text-gray-500 dark:text-gray-400">
                    No business type matches "{tagSearch.trim()}".{' '}
                    <button
                      type="button"
                      onClick={() => {
                        setOtherName(tagSearch.trim());
                        setOtherError('');
                        setOtherOpen(true);
                      }}
                      className="font-semibold text-blue-600 hover:underline dark:text-blue-400"
                    >
                      Add it as a new tag
                    </button>
                  </div>
                ) : (
                  matchingTags.map((tag) => {
                    const picked = form.tags.includes(tag.id);
                    return (
                      <button
                        key={tag.id}
                        type="button"
                        role="option"
                        aria-selected={picked}
                        disabled={picked}
                        onClick={() => {
                          pickTag(tag.id);
                          setTagSearch('');
                        }}
                        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm text-gray-700 hover:bg-blue-50 disabled:cursor-default disabled:text-gray-400 disabled:hover:bg-transparent dark:text-gray-200 dark:hover:bg-blue-500/10 dark:disabled:text-gray-500"
                      >
                        {tag.name}
                        {picked && <Check className="w-4 h-4 text-blue-600 dark:text-blue-400" aria-label="Selected" />}
                      </button>
                    );
                  })
                )}
              </div>,
              document.body,
            )}
          </div>
        )}
        {tags.length === 0 && (
          <p className="mt-2 text-xs text-gray-400 dark:text-gray-500">No business types are available yet - choose Other to add one.</p>
        )}
        <div className="mt-3">
          <Checkbox
            id="client-tag-other"
            label="Other"
            checked={otherOpen}
            onChange={() => {
              if (!otherOpen && !otherName) setOtherName(tagSearch.trim());
              setOtherOpen((open) => !open);
              setOtherError('');
            }}
            disabled={readOnly}
          />
        </div>
        {otherOpen && !readOnly && (
          <div className="mt-3 max-w-md">
            <div className="flex gap-2">
              <input
                id="client-tag-other-name"
                aria-label="New tag name"
                value={otherName}
                onChange={(e) => {
                  setOtherName(e.target.value);
                  setOtherError('');
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void saveOtherTag();
                  }
                }}
                maxLength={100}
                placeholder="Type a tag, e.g. Healthcare"
                disabled={savingTag}
                autoFocus
                className={INPUT_CLASS}
              />
              <button
                type="button"
                onClick={() => void saveOtherTag()}
                disabled={savingTag}
                className="shrink-0 rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 transition-colors disabled:opacity-50"
              >
                {savingTag ? 'Saving...' : 'Save tag'}
              </button>
            </div>
            {otherError && <p className="mt-1 text-xs text-red-600 dark:text-red-400">{otherError}</p>}
          </div>
        )}
        {errors.tags && <p className="mt-2 text-sm text-red-600 dark:text-red-400">{errors.tags}</p>}
      </FormSection>
    </div>
  );
};

/* ------------------------------------------------------------------ */
/* Points of Contact (a section of Basic information)                  */
/* ------------------------------------------------------------------ */

/** Which contact form is open: a new contact, an existing contact's id, or none. */
export type PocEditTarget = 'new' | number | null;

interface PointsOfContactSectionProps {
  /** The saved client; contacts are added against it, so it has to be saved first. */
  clientId?: number;
  companyName: string;
  country: string;
  /** This client's contacts. */
  pocs: POC[];
  readOnly: boolean;
  /** Form to open on arrival (e.g. "Add POC" / edit on the client details page). */
  initialEdit?: PocEditTarget;
  /** A contact was created or updated (it is saved straight away). */
  onSaved: (poc: POC) => void;
  /** New client: saves it (legal name required) so contacts can be added. Resolves to its id, or null. */
  onSaveClient?: () => Promise<number | null>;
  /** "Add at least one point of contact" when Save & next finds none. */
  error?: string;
}

const ADD_BUTTON_CLASS =
  'inline-flex items-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 transition-colors disabled:opacity-50';

export const PointsOfContactSection: React.FC<PointsOfContactSectionProps> = ({
  clientId, companyName, country, pocs, readOnly, initialEdit = null, onSaved, onSaveClient, error,
}) => {
  const [editing, setEditing] = useState<PocEditTarget>(readOnly ? null : initialEdit);
  const [savingClient, setSavingClient] = useState(false);
  const editingPoc = typeof editing === 'number' ? pocs.find((p) => p.id === editing) : undefined;
  const formOpen = !!clientId && (editing === 'new' || !!editingPoc);

  const description = 'The people at the client your team works with - at least one is required. Each contact is saved as soon as you add it.';
  const title = (
    <>
      Points of Contact <span className="text-red-600" aria-hidden="true">*</span>
      <span className="sr-only"> (required)</span>
    </>
  );
  const errorText = error && pocs.length === 0 ? (
    <p id="client-pocs-error" role="alert" className="mt-2 text-sm text-red-600 dark:text-red-400">{error}</p>
  ) : null;

  if (!clientId) {
    const saveThenAdd = async () => {
      if (!onSaveClient) return;
      setSavingClient(true);
      const id = await onSaveClient();
      setSavingClient(false);
      if (id) setEditing('new');
    };
    return (
      <FormSection
        title={title}
        description={description}
        actions={
          !readOnly && onSaveClient ? (
            <button type="button" onClick={() => void saveThenAdd()} disabled={savingClient} className={ADD_BUTTON_CLASS}>
              <Plus className="w-3.5 h-3.5" /> {savingClient ? 'Saving client...' : 'Add POC'}
            </button>
          ) : undefined
        }
      >
        <p className="text-sm text-gray-400 dark:text-gray-500">
          No contacts yet. Adding one saves the client first (only the legal name is needed).
        </p>
        {errorText}
      </FormSection>
    );
  }

  return (
    <FormSection
      title={title}
      description={description}
      actions={
        !readOnly && !formOpen ? (
          <button type="button" onClick={() => setEditing('new')} className={ADD_BUTTON_CLASS}>
            <Plus className="w-3.5 h-3.5" /> Add POC
          </button>
        ) : undefined
      }
    >
      <div className="space-y-4">
        {pocs.length === 0 ? (
          <div>
            <p className="text-sm text-gray-400 dark:text-gray-500">No contacts yet.</p>
            {errorText}
          </div>
        ) : (
          <ul className="divide-y divide-gray-100 dark:divide-gray-800">
            {pocs.map((poc) => (
              <li key={poc.id} className="flex items-start gap-3 py-3 first:pt-0 last:pb-0">
                <div className="w-8 h-8 rounded-full bg-blue-100 text-blue-700 flex items-center justify-center text-xs font-bold flex-shrink-0 dark:bg-blue-500/15 dark:text-blue-300">
                  {(poc.poc_name || poc.first_name || '?').substring(0, 1).toUpperCase()}
                </div>
                <div className="min-w-0 flex-1 text-sm">
                  <p className="font-semibold text-gray-900 dark:text-white">{poc.poc_name}</p>
                  {poc.designation && <p className="text-xs text-gray-600 dark:text-gray-300">{poc.designation}</p>}
                  <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-gray-500 dark:text-gray-400">
                    {poc.poc_email && <span className="inline-flex items-center gap-1 break-all"><Mail className="w-3 h-3" /> {poc.poc_email}</span>}
                    {poc.poc_mobile && <span className="inline-flex items-center gap-1"><Phone className="w-3 h-3" /> {poc.poc_mobile}</span>}
                  </div>
                </div>
                {!readOnly && !formOpen && (
                  <button
                    type="button"
                    onClick={() => setEditing(poc.id)}
                    className="p-1.5 rounded text-gray-600 hover:text-blue-800 hover:bg-blue-50 transition-all dark:text-gray-400 dark:hover:text-blue-300 dark:hover:bg-blue-500/10"
                    aria-label={`Edit ${poc.poc_name}`}
                  >
                    <Edit3 size={14} />
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}

        {formOpen && (
          <div className="rounded-lg border border-blue-200 bg-blue-50/40 p-4 dark:border-blue-500/30 dark:bg-blue-500/5">
            <p className="mb-3 text-sm font-semibold text-gray-900 dark:text-white">{editingPoc ? `Edit ${editingPoc.poc_name}` : 'Add POC'}</p>
            <PocForm
              key={editingPoc?.id ?? 'new'}
              companyId={clientId}
              companyName={companyName}
              defaultCountry={country}
              poc={editingPoc}
              showClient={false}
              onSave={(saved) => {
                onSaved(saved);
                setEditing(null);
              }}
              onCancel={() => setEditing(null)}
            />
          </div>
        )}
      </div>
    </FormSection>
  );
};

/* ------------------------------------------------------------------ */
/* 2. Identity & KYC                                                   */
/* ------------------------------------------------------------------ */

export interface IdentityVerificationSummary {
  tone: 'ok' | 'warn' | 'bad' | 'neutral';
  label: string;
  detail: string;
}

interface IdentityStepProps extends StepBaseProps {
  countryConfig: CountryConfig | null;
  verification: IdentityVerificationSummary;
}

export const IdentityStep: React.FC<IdentityStepProps> = ({ form, errors, readOnly, setField, countryConfig, verification }) => {
  const individual = form.client_type === 'individual';
  const indian = isIndianCountry(form.country);
  const taxRule = countryConfig?.tax[individual ? 'individual' : 'business'];
  const toCode = (value: string, max: number) => value.toUpperCase().replace(/\s/g, '').slice(0, max);

  return (
    <div className="space-y-4">
      <FormSection
        title="Tax identity"
        description={
          indian
            ? 'Indian clients are identified by PAN, plus GSTIN when GST registered.'
            : form.country
              ? `The tax identifier issued in ${countryConfig?.name ?? form.country}.`
              : 'Select the client country on Basic Information first.'
        }
      >
        {indian ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
            <div>
              <InputField
                id="client-pan"
                label="PAN"
                value={form.pan}
                onChange={(e) => setField('pan', toCode(e.target.value, 10))}
                error={errors.pan}
                disabled={readOnly}
                placeholder="AAAAA9999A"
                autoComplete="off"
              />
              {!errors.pan && <Hint>10-character Permanent Account Number{individual ? '' : ' of the business'}.</Hint>}
            </div>
            <div>
              <InputField
                id="client-gstin"
                label="GSTIN"
                value={form.gstin}
                onChange={(e) => setField('gstin', toCode(e.target.value, 15))}
                error={errors.gstin}
                disabled={readOnly}
                placeholder="22AAAAA0000A1Z5"
                autoComplete="off"
              />
              {!errors.gstin && <Hint>Only when GST registered. Characters 3-12 of a GSTIN are the PAN.</Hint>}
            </div>
          </div>
        ) : form.country ? (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
            <div>
              <InputField
                id="client-tax_id"
                label={taxRule?.label ?? 'Tax ID'}
                value={form.tax_id}
                onChange={(e) => setField('tax_id', e.target.value.toUpperCase().slice(0, 50))}
                error={errors.tax_id}
                disabled={readOnly}
                placeholder={taxRule?.example || ''}
                autoComplete="off"
              />
              {!errors.tax_id && (taxRule?.help || taxRule?.example) && (
                <Hint>{taxRule?.help || `e.g. ${taxRule?.example}`}</Hint>
              )}
            </div>
          </div>
        ) : null}
      </FormSection>

      {!individual && (
        <FormSection title="Registration & authorised signatory" description="The person who signs for the client; their photo ID goes in KYC Documents.">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
            <div className="md:col-span-2">
              <InputField
                id="client-registration_no"
                label={indian ? 'CIN / LLPIN / registration number' : 'Company registration number'}
                value={form.registration_no}
                onChange={(e) => setField('registration_no', e.target.value.slice(0, 50))}
                error={errors.registration_no}
                disabled={readOnly}
                placeholder={indian ? 'e.g. U72900KA2015PTC012345' : 'Registry number'}
                autoComplete="off"
              />
            </div>
            <InputField
              id="client-authorised_signatory_name"
              label="Authorised signatory name"
              value={form.authorised_signatory_name}
              onChange={(e) => setField('authorised_signatory_name', e.target.value)}
              error={errors.authorised_signatory_name}
              disabled={readOnly}
              maxLength={150}
              placeholder="Full name"
            />
            <InputField
              id="client-authorised_signatory_role"
              label="Signatory role"
              value={form.authorised_signatory_role}
              onChange={(e) => setField('authorised_signatory_role', e.target.value)}
              error={errors.authorised_signatory_role}
              disabled={readOnly}
              maxLength={100}
              placeholder="e.g. Director, CFO"
            />
          </div>
        </FormSection>
      )}

      <FormSection title="Identity verification" description="Read-only - set by a reviewer when the identity documents are verified.">
        <div className="flex items-start gap-2 text-sm">
          {verification.tone === 'ok' ? (
            <ShieldCheck className="w-5 h-5 text-green-600 flex-shrink-0" />
          ) : (
            <ShieldAlert className={`w-5 h-5 flex-shrink-0 ${verification.tone === 'bad' ? 'text-red-500' : verification.tone === 'warn' ? 'text-amber-500' : 'text-gray-400'}`} />
          )}
          <div>
            <p className="font-semibold text-gray-900 dark:text-gray-100">{verification.label}</p>
            <p className="text-xs text-gray-500 dark:text-gray-400">{verification.detail}</p>
          </div>
        </div>
      </FormSection>
    </div>
  );
};

/* ------------------------------------------------------------------ */
/* 3. Address                                                          */
/* ------------------------------------------------------------------ */

interface AddressStepProps {
  form: ClientFormState;
  errors: FieldErrors;
  readOnly: boolean;
  patchAddress: (patch: Partial<AddressValue>) => void;
}

export const AddressStep: React.FC<AddressStepProps> = ({ form, errors, readOnly, patchAddress }) => (
  <FormSection
    title={form.client_type === 'individual' ? 'Residential address' : 'Registered address'}
    description={
      <>
        Country: <strong className="font-semibold text-gray-700 dark:text-gray-200">{form.country || 'not selected'}</strong> (change it on Basic Information).
        The postal code format and lookup follow the country.
      </>
    }
  >
    <AddressFields
      idPrefix="client-address"
      value={form.address}
      onChange={patchAddress}
      country={form.country}
      errors={addressErrorsFrom(errors)}
      disabled={readOnly}
    />
  </FormSection>
);

/* ------------------------------------------------------------------ */
/* 4. Banking                                                          */
/* ------------------------------------------------------------------ */

interface BankingStepProps {
  form: ClientFormState;
  errors: FieldErrors;
  /** Bank fields are read-only (whole client read-only, or no client.banking.edit). */
  readOnly: boolean;
  noBankingPermission: boolean;
  patchBank: (patch: Partial<BankFormValue>) => void;
  maskedAccountNumber?: string;
  onRevealAccountNumber?: () => Promise<string | null>;
  /** Reviewer (client.document.verify) can set the verification status. */
  canVerify: boolean;
  verifyDisabled: boolean;
  onVerificationChange: (status: BankingVerificationStatus) => void;
}

export const BankingStep: React.FC<BankingStepProps> = ({
  form, errors, readOnly, noBankingPermission, patchBank, maskedAccountNumber, onRevealAccountNumber, canVerify, verifyDisabled, onVerificationChange,
}) => (
  <div className="space-y-4">
    <FormSection
      title="Bank account"
      description="Optional. The client's bank account (for refunds and payment matching). Changing it after verification sends it back for verification."
    >
      {noBankingPermission && (
        <p className="mb-4 text-xs rounded-md bg-gray-50 px-3 py-2 text-gray-600 dark:bg-gray-800/60 dark:text-gray-300">
          You can view the bank details but not change them.
        </p>
      )}
      <BankDetailsFields
        idPrefix="client-bank"
        value={{ ...form.bank, bank_country: form.bank.bank_country || form.country }}
        onChange={patchBank}
        errors={bankErrorsFrom(errors)}
        disabled={readOnly}
        maskedAccountNumber={maskedAccountNumber || undefined}
        onRevealAccountNumber={onRevealAccountNumber}
        verificationStatus={form.banking_verification_status}
        optional
      />
    </FormSection>

    {canVerify && (
      <FormSection title="Bank verification (reviewer)" description="Mark the account verified only after checking it against the bank proof document.">
        <div className="max-w-sm">
          <DropdownField
            id="client-banking_verification_status"
            label="Verification status"
            options={BANKING_VERIFICATION_STATUS_OPTIONS}
            value={form.banking_verification_status}
            onChange={(v) => onVerificationChange(v as BankingVerificationStatus)}
            error={errors.banking_verification_status}
            disabled={verifyDisabled}
          />
        </div>
      </FormSection>
    )}
  </div>
);

/* ------------------------------------------------------------------ */
/* 5. Commercials                                                      */
/* ------------------------------------------------------------------ */

interface CommercialsStepProps extends StepBaseProps {
  noCommercialPermission: boolean;
}

export const CommercialsStep: React.FC<CommercialsStepProps> = ({ form, errors, readOnly, setField, noCommercialPermission }) => (
  <div className="space-y-4">
    {noCommercialPermission && (
      <p className="text-xs rounded-md bg-gray-50 px-3 py-2 text-gray-600 dark:bg-gray-800/60 dark:text-gray-300">
        You can view the commercial terms but not change them.
      </p>
    )}
    <FormSection title="Payment terms" description={`Invoices are raised in ${form.currency || 'the billing currency'} (set on Basic Information).`}>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
        <DropdownField
          id="client-payment_terms"
          label="Payment terms"
          options={PAYMENT_TERMS_OPTIONS}
          value={form.payment_terms}
          onChange={(v) => setField('payment_terms', v as PaymentTerms)}
          error={errors.payment_terms}
          disabled={readOnly}
        />
        {form.payment_terms === 'custom' && (
          <InputField
            id="client-custom_payment_terms"
            label="Custom payment terms"
            value={form.custom_payment_terms}
            onChange={(e) => setField('custom_payment_terms', e.target.value)}
            error={errors.custom_payment_terms}
            disabled={readOnly}
            maxLength={150}
            placeholder="e.g. 50% advance, balance in 30 days"
          />
        )}
        <DropdownField
          id="client-billing_frequency"
          label="Billing frequency"
          options={BILLING_FREQUENCY_OPTIONS}
          value={form.billing_frequency}
          onChange={(v) => setField('billing_frequency', v as BillingFrequency)}
          error={errors.billing_frequency}
          disabled={readOnly}
        />
        <DropdownField
          id="client-invoice_requirements"
          label="Invoice requirements"
          options={INVOICE_REQUIREMENTS_OPTIONS}
          value={form.invoice_requirements}
          onChange={(v) => setField('invoice_requirements', v as InvoiceRequirements)}
          error={errors.invoice_requirements}
          disabled={readOnly}
        />
        <div className="flex flex-col justify-center gap-3 mb-5">
          <Checkbox
            id="client-po_required"
            label="Client PO required before invoicing"
            checked={form.po_required}
            onChange={(e) => setField('po_required', e.target.checked)}
            disabled={readOnly}
          />
          <Checkbox
            id="client-withholding_tax_applicable"
            label="Client withholds tax on payments"
            checked={form.withholding_tax_applicable}
            onChange={(e) => setField('withholding_tax_applicable', e.target.checked)}
            disabled={readOnly}
          />
        </div>
        {form.withholding_tax_applicable && (
          <InputField
            id="client-withholding_tax_percentage"
            label="Withholding tax %"
            type="number"
            inputMode="decimal"
            min={0}
            max={100}
            step="0.01"
            value={form.withholding_tax_percentage}
            onChange={(e) => setField('withholding_tax_percentage', e.target.value)}
            error={errors.withholding_tax_percentage}
            disabled={readOnly}
            placeholder="e.g. 10"
          />
        )}
      </div>
    </FormSection>

    <FormSection title="Billing contact" description="Who receives invoices and payment reminders.">
      <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
        <InputField
          id="client-billing_contact"
          label="Billing contact"
          value={form.billing_contact}
          onChange={(e) => setField('billing_contact', e.target.value)}
          error={errors.billing_contact}
          disabled={readOnly}
          maxLength={150}
          placeholder="Name of the accounts contact"
        />
        <InputField
          id="client-billing_email"
          label="Billing email"
          type="email"
          value={form.billing_email}
          onChange={(e) => setField('billing_email', e.target.value)}
          error={errors.billing_email}
          disabled={readOnly}
          placeholder="accounts@client.com"
          autoComplete="off"
        />
        <div className="md:col-span-2">
          <FieldShell label="Commercial remarks" htmlFor="client-commercial_remarks" error={errors.commercial_remarks}>
            <textarea
              id="client-commercial_remarks"
              value={form.commercial_remarks}
              onChange={(e) => setField('commercial_remarks', e.target.value)}
              disabled={readOnly}
              rows={3}
              placeholder="Anything finance should know about invoicing this client"
              className={TEXTAREA_CLASS}
            />
          </FieldShell>
        </div>
      </div>
    </FormSection>
  </div>
);
