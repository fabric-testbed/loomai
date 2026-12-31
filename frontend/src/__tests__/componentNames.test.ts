import { describe, expect, it } from 'vitest';
import { usedComponentNames } from '../components/EditorPanel';

describe('usedComponentNames', () => {
  it('counts the short name of a submitted node component', () => {
    // FABlib names a provisioned VM's component "<node>-<name>".
    const names = usedComponentNames({ name: 'vm1', components: [{ name: 'vm1-nic1' }] });
    expect(names).toContain('nic1');
  });

  it('keeps draft component names as they are', () => {
    expect(usedComponentNames({ name: 'vm1', components: [{ name: 'nic1' }, { name: 'gpu1' }] }))
      .toEqual(['nic1', 'gpu1']);
  });

  it('does not strip another node prefix', () => {
    expect(usedComponentNames({ name: 'vm1', components: [{ name: 'vm10-nic1' }] }))
      .toEqual(['vm10-nic1']);
  });

  it('is empty without a node', () => {
    expect(usedComponentNames(undefined)).toEqual([]);
  });
});
