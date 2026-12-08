import { SocialPlatformAdapter, PublishOptions, PublishResult, publishUnavailable } from './baseAdapter';
import { logger } from '../../utils/logger';

export class BlueskyAdapter implements SocialPlatformAdapter {
  readonly platformName = 'BLUESKY';

  validatePayload(content: string, options?: PublishOptions): { valid: boolean; error?: string } {
    if (content.length > 300) {
      return { valid: false, error: 'Bluesky skeletal post exceeds 300 character limit.' };
    }
    return { valid: true };
  }

  async publish(accessToken: string, platformAccountId: string, content: string, options?: PublishOptions): Promise<PublishResult> {
    const validation = this.validatePayload(content, options);
    if (!validation.valid) {
      return { success: false, error: validation.error };
    }

    return publishUnavailable('BLUESKY', 'AT Protocol publishing is not implemented yet (Phase 4)');
  }
}

export const blueskyAdapter = new BlueskyAdapter();
