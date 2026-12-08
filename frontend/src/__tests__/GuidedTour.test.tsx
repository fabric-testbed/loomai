import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import GuidedTour from '../components/GuidedTour';
import type { TourStep } from '../data/tourSteps';

const steps = [
  {
    id: 'img',
    title: 'With image',
    content: 'Body',
    targetSelector: '_fullscreen',
    tooltipPosition: 'bottom',
    imageUrl: '/tours/overview-map.jpg',
    imageAlt: 'Map',
  },
] as unknown as TourStep[];

function renderTour() {
  return render(
    <GuidedTour
      active
      steps={steps}
      step={0}
      onStepChange={vi.fn()}
      onDismiss={vi.fn()}
      onClose={vi.fn()}
      onOpenSettings={vi.fn()}
      onCloseSettings={vi.fn()}
      settingsOpen={false}
      onSwitchView={vi.fn()}
      currentView="landing"
      tourContext={{}}
    />,
  );
}

describe('GuidedTour images', () => {
  afterEach(() => { delete (window as any).__LOOMAI_BASE_PATH; });

  it('serves tour images under the hub base path', () => {
    (window as any).__LOOMAI_BASE_PATH = '/user/someone';
    renderTour();
    expect(screen.getByAltText('Map').getAttribute('src')).toBe('/user/someone/tours/overview-map.jpg');
  });

  it('keeps the plain path when standalone', () => {
    renderTour();
    expect(screen.getByAltText('Map').getAttribute('src')).toBe('/tours/overview-map.jpg');
  });
});
