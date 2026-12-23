import React, { useId } from 'react';
import { Dropdown, type DropdownProps } from '../Dropdown';
import { FieldShell } from './FieldShell';

interface DropdownFieldProps extends Omit<DropdownProps, 'invalid' | 'ariaDescribedBy'> {
  label?: string;
  required?: boolean;
  optional?: boolean;
  error?: string;
  hint?: React.ReactNode;
  /** Classes for the field wrapper (e.g. md:col-span-2). */
  fieldClassName?: string;
}

/** Label + Dropdown + error / hint - the onboarding forms' standard select field. */
export const DropdownField: React.FC<DropdownFieldProps> = ({ label, required, optional, error, hint, fieldClassName, id, ...dropdown }) => {
  const autoId = useId();
  const controlId = id || `field-${autoId}`;
  return (
    <FieldShell label={label} htmlFor={controlId} required={required} optional={optional} error={error} hint={hint} className={fieldClassName}>
      <Dropdown id={controlId} invalid={!!error} ariaDescribedBy={error ? `${controlId}-error` : undefined} {...dropdown} />
    </FieldShell>
  );
};
