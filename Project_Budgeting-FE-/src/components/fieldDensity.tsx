import React, { createContext, useContext } from 'react';
import { INPUT_CLASS, INPUT_ERROR_CLASS, LABEL_CLASS } from './onboarding/fieldStyles';

/**
 * Opt-in compact, enterprise-density form style (the KYC drawers' uppercase labels and tighter
 * fields). Wrap a form in <CompactFields> and every InputField / SelectField inside it that
 * doesn't pass its own labelClassName picks the compact style up - so shared field components
 * (e.g. the vendor wizard's step sections) can render compact inside a drawer without editing
 * each field. Everything outside a provider keeps the default style.
 */
export const COMPACT_LABEL = LABEL_CLASS;
export const COMPACT_FIELD_PADDING = 'py-2';
/** Bordered onboarding control used by InputField / SelectField inside <CompactFields>. */
export const COMPACT_INPUT = INPUT_CLASS;
export const COMPACT_INPUT_ERROR = INPUT_ERROR_CLASS;

type FieldDensity = 'default' | 'compact' | 'modal';

const FieldDensityContext = createContext<FieldDensity>('default');

export const CompactFields: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <FieldDensityContext.Provider value="compact">{children}</FieldDensityContext.Provider>
);

/**
 * Opt-in style for short forms inside a modal (48px bordered fields, violet focus ring - see
 * MODAL_INPUT_CLASS). Fields inside drop their own bottom margin, so the form controls spacing
 * with a grid / space-y gap.
 */
export const ModalFormFields: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <FieldDensityContext.Provider value="modal">{children}</FieldDensityContext.Provider>
);

// eslint-disable-next-line react-refresh/only-export-components
export const useFieldDensity = () => useContext(FieldDensityContext);
