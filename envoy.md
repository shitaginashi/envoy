
class PostPerformance:

    platform: str

    post_id: str

    timestamp: datetime

    views: int | None
    likes: int | None
    shares: int | None
    reposts: int | None
    comments: int | None

    followers_before: int | None
    followers_after: int | None

    engagement_score: float | None

social-core/
│
├── adapters/
│   ├── bluesky/
│   ├── mastodon/
│   └── reddit/
│
├── content/
│   └── queue/
│
├── analytics/
│
├── scheduler/
│
└── database/

class PlatformAdapter:

    def authenticate(self):
        pass

    def publish_post(self, content):
        pass

    def get_post_metrics(self, post_id):
        pass

    def get_account_metrics(self):
        pass

trait Adapter {

    fn validate(
        &self,
        request: &PublishRequest,
    ) -> Result<(), ValidationError>;

    fn publish(
        &self,
        request: PublishRequest,
    ) -> Result<PublishResult, PublishError>;

    fn metrics(
        &self,
        post_id: PostId,
    ) -> Result<MetricsSnapshot, MetricsError>;
}

feat(core): introduce platform identity
