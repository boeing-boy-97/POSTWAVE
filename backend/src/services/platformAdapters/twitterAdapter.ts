import { SocialPlatformAdapter, PublishOptions, PublishResult, publishUnavailable } from './baseAdapter';

/**
 * X (Twitter) adapter.
 * X API access and pricing tiers must be chosen by the owner before this can
 * publish. Until then, publishing returns an explicit failure instead of a
 * generated post ID.
 */
export class TwitterAdapter implements SocialPlatformAdapter {
  readonly platformName = 'TWITTER';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (content.length > 280 && !content.includes('---')) {
      return { valid: false, error: `X/Twitter single tweet exceeds 280 characters (Current: ${content.length}). Split with '---' for thread.` };
    }
    return { valid: true };
  }

  async publish(_accessToken: string, _platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    const validation = this.validatePayload(content, options);
    if (!validation.valid) {
      return { success: false, error: validation.error };
    }
    return publishUnavailable('X', 'X API access tier is not selected and publishing is not implemented yet');
  }
}

export const twitterAdapter = new TwitterAdapter();
