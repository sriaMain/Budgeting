import React, { forwardRef } from 'react';
import { useFieldDensity, COMPACT_LABEL, COMPACT_INPUT, COMPACT_INPUT_ERROR } from './fieldDensity';
import { MODAL_INPUT_CLASS, MODAL_LABEL_CLASS } from './onboarding/fieldStyles';

interface Option {
  value: string;
  label: string;
}

interface SelectFieldProps extends React.SelectHTMLAttributes<HTMLSelectElement> {
  label?: string;
  error?: string;
  options: Option[];
  placeholder?: string;
  /** Overrides the label's className entirely (opt-in - omit to keep the default style). */
  labelClassName?: string;
}

export const SelectField = forwardRef<HTMLSelectElement, SelectFieldProps>(
  ({ label, error, options, placeholder, className = '', id, labelClassName, ...props }, ref) => {
    const selectId = id || (label ? label.toLowerCase().replace(/\s+/g, '-') : undefined);
    const density = useFieldDensity();
    const compact = density === 'compact';
    const modal = density === 'modal';
    const labelClass = labelClassName || (compact ? COMPACT_LABEL : modal ? MODAL_LABEL_CLASS : undefined);
    const boxedInput = compact ? COMPACT_INPUT : modal ? MODAL_INPUT_CLASS : null;

    return (
      <div className={modal ? 'w-full' : 'w-full mb-5'}>
        {label && (
          <label htmlFor={selectId} className={labelClass || "block text-base font-medium text-gray-900 mb-2 dark:text-gray-200"}>
            {label.endsWith('*') ? (
              <>{label.slice(0, -1).trimEnd()} <span className="text-red-500">*</span></>
            ) : label}
          </label>
        )}
        <select
          ref={ref}
          id={selectId}
          className={boxedInput ? `${boxedInput} ${error ? COMPACT_INPUT_ERROR : ''} ${className}` : `
            w-full px-4 py-3.5
            bg-input-bg dark:bg-gray-800
            text-gray-900 dark:text-gray-100
            rounded-lg
            shadow-[0_2px_5px_rgba(0,0,0,0.03)] dark:shadow-none
            focus:outline-none focus:ring-2 focus:ring-brand-800 focus:bg-white dark:focus:bg-gray-800 dark:focus:ring-violet-500
            transition-all duration-200 ease-in-out
            disabled:opacity-50 disabled:cursor-not-allowed
            ${error ? 'ring-2 ring-red-500 bg-red-50 dark:bg-red-950/40' : ''}
            ${className}
          `}
          aria-invalid={!!error}
          {...props}
        >
          {placeholder && <option value="">{placeholder}</option>}
          {(options || []).map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
        {error && (
          <p className="mt-1.5 text-sm text-red-600 dark:text-red-400" role="alert">
            {error}
          </p>
        )}
      </div>
    );
  }
);

SelectField.displayName = 'SelectField';
