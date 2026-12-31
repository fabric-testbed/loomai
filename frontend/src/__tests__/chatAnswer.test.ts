import { describe, expect, it } from 'vitest';
import { cleanAnswer } from '../utils/chatAnswer';

describe('cleanAnswer', () => {
  it('drops the marker and the restated request, keeps the result text', () => {
    const answer = [
      'FINAL ANSWER',
      'Request: Find hosts with 2 GPUs available',
      'Result: Found 14 hosts across 11 sites.',
      '',
      '| Host | Site |',
      '|---|---|',
      '| star-w4 | STAR |',
    ].join('\n');
    expect(cleanAnswer(answer)).toBe([
      'Found 14 hosts across 11 sites.',
      '',
      '| Host | Site |',
      '|---|---|',
      '| star-w4 | STAR |',
    ].join('\n'));
  });

  it('handles bold and heading markers', () => {
    expect(cleanAnswer('## FINAL ANSWER\n**Request:** x\n**Result:** y')).toBe('y');
    expect(cleanAnswer('**FINAL ANSWER:**\n\nRequest: x\nResult: y')).toBe('y');
  });

  it('handles everything on one line', () => {
    expect(cleanAnswer('FINAL ANSWER Request: find hosts Result: Found 3 hosts.\n\nmore')).toBe('Found 3 hosts.\n\nmore');
    expect(cleanAnswer('FINAL ANSWER: 3 sites have GPUs.')).toBe('3 sites have GPUs.');
  });

  it('leaves other text alone', () => {
    expect(cleanAnswer('No marker here.\nResult: kept')).toBe('No marker here.\nResult: kept');
    expect(cleanAnswer('```\nFINAL ANSWER\n```')).toBe('```\nFINAL ANSWER\n```');
    expect(cleanAnswer('FINAL ANSWER\nThe answer.\nResult: kept')).toBe('The answer.\nResult: kept');
  });
});
