import { SocialPlatformAdapter, PublishOptions, PublishResult, publishUnavailable } from './baseAdapter';
import { logger } from '../../utils/logger';

export class YouTubeAdapter implements SocialPlatformAdapter {
  readonly platformName = 'YOUTUBE';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (content.length > 5000) {
      return { valid: false, error: `YouTube community post exceeds 5,000 character limit.` };
    }
    return { valid: true };
  }

  async publish(accessToken: string, platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    const validation = this.validatePayload(content, options);
    if (!validation.valid) {
      return { success: false, error: validation.error };
    }

    logger.warn('YouTube publish requested for channel %s but YouTube publishing is not implemented yet', platformAccountId);
    return publishUnavailable('YOUTUBE', 'YouTube upload and community posting are not implemented yet (Phase 4)');
  }
}

export const youtubeAdapter = new YouTubeAdapter();
