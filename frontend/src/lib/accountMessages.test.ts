/**
 * Unit tests (not live integration tests). They check the copy and the pre-save eligibility rules
 * that mirror the server. No network call is made.
 */
import { describe, expect, it } from 'vitest';
import {
  describeAccountType,
  describeConnectResult,
  instagramMediaProblem,
  publishEligibilityProblem,
} from './accountMessages';

describe('describeConnectResult', () => {
  it('confirms only a connected result', () => {
    expect(describeConnectResult('connected')).toMatch(/confirmed/);
  });

  it('explains a cancelled connection', () => {
    expect(describeConnectResult('denied', 'access_denied')).toMatch(/cancelled/);
  });

  it('maps known failure codes to plain language and never echoes the code', () => {
    const message = describeConnectResult('error', 'ACCOUNT_OWNED_BY_ANOTHER_MEMBER');
    expect(message).toMatch(/another member/);
    expect(message).not.toMatch(/ACCOUNT_OWNED/);
  });

  it('gives a generic message for unknown codes', () => {
    expect(describeConnectResult('error', 'SOMETHING_NEW')).toBe('The connection could not be completed. Try again.');
  });

  it('returns null for unknown statuses so nothing is shown', () => {
    expect(describeConnectResult('weird')).toBeNull();
  });
});

describe('describeAccountType', () => {
  it('names business and creator accounts', () => {
    expect(describeAccountType('BUSINESS')).toBe('Business account');
    expect(describeAccountType('MEDIA_CREATOR')).toBe('Creator account');
  });

  it('shows nothing when the platform did not return a type', () => {
    expect(describeAccountType(null)).toBeNull();
    expect(describeAccountType('PERSONAL')).toBeNull();
  });
});

describe('instagramMediaProblem', () => {
  it('accepts JPEG images and MP4 or MOV videos', () => {
    expect(instagramMediaProblem('https://cdn.example.com/a.jpg')).toBeNull();
    expect(instagramMediaProblem('https://cdn.example.com/a.JPEG?v=2')).toBeNull();
    expect(instagramMediaProblem('https://cdn.example.com/clip.mp4')).toBeNull();
    expect(instagramMediaProblem('https://cdn.example.com/clip.mov')).toBeNull();
  });

  it('refuses a missing URL', () => {
    expect(instagramMediaProblem(null)).toMatch(/JPEG/);
  });

  it('refuses non-https and credential-bearing URLs', () => {
    expect(instagramMediaProblem('http://cdn.example.com/a.jpg')).toMatch(/https/);
    expect(instagramMediaProblem('https://user:pw@cdn.example.com/a.jpg')).toMatch(/https/);
  });

  it('refuses preset images that do not end in a supported extension', () => {
    expect(
      instagramMediaProblem('https://images.unsplash.com/photo-1?w=800&auto=format&fit=crop&q=80'),
    ).toMatch(/JPEG/);
  });
});

describe('publishEligibilityProblem', () => {
  const jpg = 'https://cdn.example.com/a.jpg';

  it('lets a text post to Facebook through', () => {
    expect(publishEligibilityProblem({ selectedPlatforms: ['FACEBOOK'], mediaUrl: null, caption: 'Hi' })).toBeNull();
  });

  it('requires media when Instagram is selected', () => {
    expect(publishEligibilityProblem({ selectedPlatforms: ['INSTAGRAM'], mediaUrl: null, caption: 'Hi' })).toMatch(
      /JPEG/,
    );
  });

  it('accepts Instagram with a supported image', () => {
    expect(publishEligibilityProblem({ selectedPlatforms: ['INSTAGRAM'], mediaUrl: jpg, caption: 'Hi' })).toBeNull();
  });

  it('refuses captions over the Instagram limit', () => {
    const problem = publishEligibilityProblem({
      selectedPlatforms: ['INSTAGRAM'],
      mediaUrl: jpg,
      caption: 'x'.repeat(2201),
    });
    expect(problem).toMatch(/2200/);
  });

  it('refuses media on a mixed post, because only Instagram can publish media', () => {
    expect(
      publishEligibilityProblem({ selectedPlatforms: ['INSTAGRAM', 'FACEBOOK'], mediaUrl: jpg, caption: 'Hi' }),
    ).toMatch(/only be published to Instagram/);
    expect(publishEligibilityProblem({ selectedPlatforms: ['FACEBOOK'], mediaUrl: jpg, caption: 'Hi' })).toMatch(
      /only be published to Instagram/,
    );
  });

  it('does not block when nothing is selected yet', () => {
    expect(publishEligibilityProblem({ selectedPlatforms: [], mediaUrl: null, caption: '' })).toBeNull();
  });
});
