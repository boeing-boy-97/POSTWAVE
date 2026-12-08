import { SocialPlatformAdapter, PublishOptions, PublishResult, publishUnavailable } from './baseAdapter';
import { logger } from '../../utils/logger';

export class FacebookAdapter implements SocialPlatformAdapter {
  readonly platformName = 'FACEBOOK';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    return { valid: true };
  }

  async publish(accessToken: string, platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    logger.warn('Facebook publish requested for Page %s but Facebook Page publishing is not implemented yet', platformAccountId);
    return publishUnavailable('FACEBOOK', 'Page publishing is not implemented yet (awaiting Phase 3 integration)');
  }
}

export class TikTokAdapter implements SocialPlatformAdapter {
  readonly platformName = 'TIKTOK';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (!options?.mediaUrl) {
      return { valid: false, error: 'TikTok Content Posting API requires a video media asset.' };
    }
    return { valid: true };
  }

  async publish(accessToken: string, platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    return publishUnavailable('TIKTOK', 'Content Posting API access requires TikTok developer approval and audit');
  }
}

export class ThreadsAdapter implements SocialPlatformAdapter {
  readonly platformName = 'THREADS';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (content.length > 500) {
      return { valid: false, error: 'Threads single post exceeds 500 character limit.' };
    }
    return { valid: true };
  }

  async publish(accessToken: string, platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    return publishUnavailable('THREADS', 'Threads publishing is not implemented and is outside the v1 platform scope');
  }
}

export const facebookAdapter = new FacebookAdapter();
export const tiktokAdapter = new TikTokAdapter();
export const threadsAdapter = new ThreadsAdapter();
