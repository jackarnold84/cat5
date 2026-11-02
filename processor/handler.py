from dataclasses import asdict
from time import monotonic
from typing import Any, Dict, Optional

from espn_api.basketball import League
from espn_api.requests.espn_requests import ESPNAccessDenied
from pydantic import ValidationError
from pydantic.dataclasses import dataclass

from .db import DBWriter
from .espn_auth import league_credentials
from .injuries import load_return_estimates
from .processor import Processor
from cat5.matchup import MAX_RANDOM_TRIALS

IN_PROGRESS = 'IN_PROGRESS'
SUCCESS = 'SUCCESS'
ERROR = 'ERROR'


@dataclass
class LambdaPayload:
    tag: str
    leagueId: str
    year: int
    iter: Optional[int] = None


@dataclass
class LambdaRespose:
    status: str
    msg: Optional[str] = ''
    tag: Optional[str] = ''


def lambda_handler(event: Dict[str, Any], _) -> Dict[str, Any]:
    try:
        return handler(event, _)
    except Exception as e:
        print('----- unexpected lambda error -----')
        print(e)
        print('-----------------------------------')
        raise e


def handler(event: Dict[str, Any], _) -> Dict[str, Any]:
    deadline = monotonic() + 120
    if callable(getattr(_, 'get_remaining_time_in_millis', None)):
        deadline = min(deadline, monotonic() + max(0, _.get_remaining_time_in_millis() / 1000 - 20))
    resp = LambdaRespose(IN_PROGRESS)
    db = DBWriter()

    # read event payload
    print('--> parsing event')
    payload = event
    if event.get('detail-type') == 'Scheduled Event':
        payload = event.get('detail', {})

    try:
        lambda_payload = LambdaPayload(**payload)
        resp.tag = lambda_payload.tag
    except ValidationError as e:
        resp.status = ERROR
        resp.msg = f'invalid payload: {e}'
        return asdict(resp)

    # fetch espn league
    print('--> fetching league from espn')
    try:
        league = League(
            lambda_payload.leagueId,
            lambda_payload.year,
            **league_credentials(),
        )
        box_scores = league.box_scores()
    except ESPNAccessDenied:
        # The pinned ESPN library includes cookie values in its exception.
        raise RuntimeError('ESPN denied access; check the private league cookies') from None

    # process cat5 data
    print('--> running cat5 processor')
    load_return_estimates(league)
    processor = Processor(league, box_scores)
    processor.deadline = deadline
    if lambda_payload.iter is not None:
        processor.n_iter = max(0, min(lambda_payload.iter, MAX_RANDOM_TRIALS))
    cat5_instance = processor.build()
    cat5_instance_dict = asdict(cat5_instance)

    # write to db
    print('--> saving update to db')
    db.write(lambda_payload.tag, cat5_instance_dict)

    resp.status = SUCCESS
    resp.msg = 'update saved to db'
    return asdict(resp)
