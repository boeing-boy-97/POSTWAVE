import { describe, expect, it } from 'vitest';
import { backendPlatform, captionsForSelection } from './platformCaptions';

describe('platform captions (unit)', () => {
  it('maps the composer TWITTER tab to the backend X key', () => {
    expect(backendPlatform('TWITTER')).toBe('X');
    expect(backendPlatform('linkedin')).toBe('LINKEDIN');
  });

  it('keeps only selected platforms with non-blank captions', () => {
    const variants = { INSTAGRAM: 'ig text', TWITTER: '  x text  ', LINKEDIN: '   ', FACEBOOK: 'fb text' };
    expect(captionsForSelection(variants, ['INSTAGRAM', 'X'])).toEqual({
      INSTAGRAM: 'ig text',
      X: 'x text',
    });
  });

  it('returns an empty map when nothing is selected or written', () => {
    expect(captionsForSelection({ INSTAGRAM: 'a' }, [])).toEqual({});
    expect(captionsForSelection({ INSTAGRAM: '' }, ['INSTAGRAM'])).toEqual({});
  });
});
