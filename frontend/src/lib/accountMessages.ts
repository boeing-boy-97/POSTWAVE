/**
 * Plain-language messages for connection results and publish eligibility.
 *
 * These are pure functions so they can be unit-tested. They never show server codes, HTTP statuses,
 * or provider product names as the user-facing copy; unknown codes get a generic message.
 */

const CONNECT_REASONS: Record<string, string> = {
  ACCOUNT_OWNED_BY_ANOTHER_MEMBER:
    'This account is already connected by another member of this workspace. Ask them to disconnect it, or connect a different account.',
  OAUTH_STATE_INVALID:
    'This connection link has expired or was already used. Start the connection again from this page.',
  PROVIDER_EXCHANGE_FAILED:
    'The platform did not complete the connection. Try again. If it keeps failing, check that the account is a Business or Creator account.',
  UNSUPPORTED_PLATFORM: 'This platform cannot be connected yet.',
  PLATFORM_NOT_AVAILABLE: 'This platform is not set up on the server yet, so it cannot be connected.',
  MISSING_PARAMETERS: 'The platform returned an incomplete response. Try connecting again.',
  INTERNAL_ERROR: 'Something went wrong while saving the connection. Try again shortly.',
};

/** Message for a connection result that came back on the accounts page. */
export function describeConnectResult(status: string, reason?: string | null): string | null {
  if (status === 'connected') return 'Account connected. The platform confirmed the connection.';
  if (status === 'denied') return 'The connection was cancelled on the platform. Nothing was connected.';
  if (status === 'error') {
    return (reason && CONNECT_REASONS[reason]) || 'The connection could not be completed. Try again.';
  }
  return null;
}

/** Friendly account type. Only shown when the platform returned it. */
export function describeAccountType(accountType: string | null | undefined): string | null {
  if (accountType === 'BUSINESS') return 'Business account';
  if (accountType === 'MEDIA_CREATOR' || accountType === 'CREATOR') return 'Creator account';
  return null;
}

const INSTAGRAM_CAPTION_MAX = 2200;

/**
 * Same rule as the server: a public https URL whose path ends in .jpg/.jpeg (image) or .mp4/.mov (video).
 * Returns null when the URL is acceptable, otherwise the reason in plain language.
 */
export function instagramMediaProblem(url: string | null | undefined): string | null {
  if (!url) return 'Instagram posts need a JPEG image (.jpg) or an MP4 or MOV video. Upload one to continue.';
  const value = url.trim();
  if (!/^https:\/\/[^\s/]+/.test(value) || /^https:\/\/[^/]*@/.test(value)) {
    return 'Instagram needs a public https:// media link.';
  }
  const path = value.split(/[?#]/)[0].toLowerCase();
  if (path.endsWith('.jpg') || path.endsWith('.jpeg') || path.endsWith('.mp4') || path.endsWith('.mov')) {
    return null;
  }
  return 'Instagram accepts only JPEG images (.jpg) and MP4 or MOV videos. Upload one of those instead of a preset image.';
}

export interface EligibilityInput {
  /** Platforms of the accounts currently selected, for example ["INSTAGRAM", "FACEBOOK"]. */
  selectedPlatforms: string[];
  /** Media attached to the post, or null for text only. */
  mediaUrl: string | null;
  /** The caption that will be saved. */
  caption: string;
}

/**
 * Returns the first problem that would make the server refuse this post, or null when it can be saved.
 * This mirrors server-side checks so the user sees the reason before pressing a button.
 */
export function publishEligibilityProblem(input: EligibilityInput): string | null {
  const { selectedPlatforms, mediaUrl, caption } = input;
  if (selectedPlatforms.length === 0) return null;

  const instagram = selectedPlatforms.includes('INSTAGRAM');
  const others = selectedPlatforms.filter((p) => p !== 'INSTAGRAM');

  if (instagram) {
    if (caption.length > INSTAGRAM_CAPTION_MAX) {
      return `Instagram captions can be at most ${INSTAGRAM_CAPTION_MAX} characters. Shorten the caption or deselect Instagram.`;
    }
    const mediaProblem = instagramMediaProblem(mediaUrl);
    if (mediaProblem) return mediaProblem;
  }

  if (mediaUrl && others.length > 0) {
    return 'Media can only be published to Instagram for now. Remove the media or deselect the other channels.';
  }
  return null;
}
