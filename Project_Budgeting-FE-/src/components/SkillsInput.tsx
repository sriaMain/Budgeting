import React, { useState } from 'react';
import { X } from 'lucide-react';
import { LABEL_CLASS } from './onboarding/fieldStyles';

interface SkillsInputProps {
  label?: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
}

const parseSkills = (value: string): string[] =>
  value.split(',').map((s) => s.trim()).filter(Boolean);

/** Comma-separated string in, comma-separated string out - the underlying
 * "skills" field stays a plain TextField (no backend/schema change), this
 * just gives the freelancer a type-one-press-Enter-repeat tag UI instead of
 * a raw textarea. */
export const SkillsInput: React.FC<SkillsInputProps> = ({
  label, value, onChange, placeholder = 'Type a skill and press Enter', disabled,
}) => {
  const [draft, setDraft] = useState('');
  const skills = parseSkills(value);

  const commitDraft = () => {
    const skill = draft.trim();
    setDraft('');
    if (!skill) return;
    if (skills.some((s) => s.toLowerCase() === skill.toLowerCase())) return;
    onChange([...skills, skill].join(', '));
  };

  const removeSkill = (skill: string) => {
    onChange(skills.filter((s) => s !== skill).join(', '));
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' || e.key === ',') {
      e.preventDefault();
      commitDraft();
    } else if (e.key === 'Backspace' && !draft && skills.length > 0) {
      removeSkill(skills[skills.length - 1]);
    }
  };

  return (
    // With a label it is a standalone field; without one it sits inside a FieldShell, which already
    // provides the label and bottom margin.
    <div className={`w-full ${label ? 'mb-5' : ''}`}>
      {label && <label className={LABEL_CLASS}>{label}</label>}
      <div
        className={`w-full min-h-10 px-2 py-1 rounded-lg border border-gray-300 bg-gray-50/60 shadow-xs flex flex-wrap items-center gap-1.5 transition-colors dark:border-gray-700 dark:bg-gray-800 ${
          disabled
            ? 'cursor-not-allowed bg-gray-100 dark:bg-gray-800/60'
            : 'hover:border-gray-400 focus-within:border-blue-600 focus-within:bg-white focus-within:ring-3 focus-within:ring-blue-600/15 dark:focus-within:border-violet-500 dark:focus-within:ring-violet-500/20'
        }`}
      >
        {skills.map((skill) => (
          <span
            key={skill}
            className="flex items-center gap-1 bg-blue-50 text-blue-700 text-xs font-medium pl-2.5 pr-1.5 py-1 rounded-full ring-1 ring-blue-200 dark:bg-blue-500/15 dark:text-blue-300 dark:ring-blue-500/30"
          >
            {skill}
            {!disabled && (
              <button
                type="button"
                onClick={() => removeSkill(skill)}
                className="hover:text-red-600 rounded-full dark:hover:text-red-400"
                aria-label={`Remove ${skill}`}
              >
                <X size={13} />
              </button>
            )}
          </span>
        ))}
        {!disabled && (
          <input
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={handleKeyDown}
            onBlur={commitDraft}
            placeholder={skills.length === 0 ? placeholder : ''}
            aria-label={label || 'Add a skill'}
            className="flex-1 min-w-[8rem] bg-transparent outline-none text-sm text-gray-900 placeholder:text-gray-400 px-1 py-1 dark:text-gray-100 dark:placeholder:text-gray-500"
          />
        )}
      </div>
    </div>
  );
};
