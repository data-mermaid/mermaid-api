from .base import ERROR, OK, WARN, BaseValidator, validator_result


class FishCountValidator(BaseValidator):
    INVALID_FISH_COUNT = "invalid_fish_count"

    def __init__(self, observations_path, observation_count_path, **kwargs):
        self.observations_path = observations_path
        self.observation_count_path = observation_count_path
        super().__init__(**kwargs)

    def _get_fish_count(self, obs):
        """Return the observation's count, or None if it isn't a non-negative integer."""
        try:
            fish_count = int(self.get_value(obs, self.observation_count_path))
        except Exception:
            return None
        return fish_count if fish_count >= 0 else None

    @validator_result
    def check_fish_count(self, obs):
        context = {"observation_id": obs.get("id")}
        if self._get_fish_count(obs) is None:
            return ERROR, self.INVALID_FISH_COUNT, context
        return OK, None, context

    def __call__(self, collect_record, **kwargs):
        obs = self.get_value(collect_record, self.observations_path) or []
        return [self.check_fish_count(ob) for ob in obs]


class TotalFishCountValidator(FishCountValidator):
    MIN_TOTAL_FISH_COUNT = "minimum_total_fish_count"
    FISH_COUNT_MIN = 10

    def __init__(self, observations_path, observation_count_path, **kwargs):
        self.observations_path = observations_path
        self.observation_count_path = observation_count_path
        super().__init__(observations_path, observation_count_path, **kwargs)

    @validator_result
    def __call__(self, collect_record, **kwargs):
        # Validators are shared across requests, so total per call rather than on the instance.
        obs = self.get_value(collect_record, self.observations_path) or []
        total = sum(self._get_fish_count(ob) or 0 for ob in obs)
        if total < self.FISH_COUNT_MIN:
            return WARN, self.MIN_TOTAL_FISH_COUNT, {"minimum_fish_count": self.FISH_COUNT_MIN}

        return OK
