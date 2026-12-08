import React from 'react';

/**
 * The standard "AI" sparkles mark (one large and one small four-point star).
 * Uses currentColor, so it takes the text colour of whatever contains it.
 * Decorative: always pair it with a visible text label.
 */
export default function SparklesIcon({ size = 18, className }: { size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" className={className} focusable="false">
      <path d="M10 3Q10.8 9.2 17 10Q10.8 10.8 10 17Q9.2 10.8 3 10Q9.2 9.2 10 3Z" fill="currentColor" />
      <path d="M18 14Q18.4 17.1 21.5 17.5Q18.4 17.9 18 21Q17.6 17.9 14.5 17.5Q17.6 17.1 18 14Z" fill="currentColor" />
    </svg>
  );
}
