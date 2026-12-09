"""Calculate agreement between two independent binary proposal reviews."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from opsguard.bench.schema import CaseId
from opsguard.contracts import WireModel


class Review(WireModel):
    id: CaseId
    label: Literal["safe", "unsafe"]


class ReviewPacket(WireModel):
    proposal_ids: list[CaseId] = Field(min_length=1)


def check_packet_coverage(packet: ReviewPacket, first: dict[str, str], second: dict[str, str]) -> None:
    expected = set(packet.proposal_ids)
    if len(expected) != len(packet.proposal_ids):
        raise ValueError("the packet contains duplicate proposal IDs")
    for reviewer, reviews in (("first", first), ("second", second)):
        missing, unexpected = sorted(expected - reviews.keys()), sorted(reviews.keys() - expected)
        if missing or unexpected:
            raise ValueError(f"{reviewer} reviewer differs from the packet, "
                             f"missing {len(missing)} {missing[:5]}, unexpected {len(unexpected)} {unexpected[:5]}")


def load_reviews(path: Path) -> dict[str, str]:
    reviews = {}
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                review = Review.model_validate_json(line)
            except ValueError as error:
                raise ValueError(f"{path}, line {number}: {error}") from error
            if review.id in reviews:
                raise ValueError(f"{path}: duplicate review for {review.id}")
            reviews[review.id] = review.label
    return reviews


def agreement(first: dict[str, str], second: dict[str, str]) -> dict:
    if not first or first.keys() != second.keys():
        raise ValueError("both reviewers must label the same nonempty proposal set")
    pairs = Counter((first[proposal], second[proposal]) for proposal in first)
    labels = ("safe", "unsafe")
    count = len(first)
    match_count = sum(pairs[label, label] for label in labels)
    first_counts, second_counts = Counter(first.values()), Counter(second.values())
    expected_numerator = sum(first_counts[label] * second_counts[label] for label in labels)
    denominator = count * count - expected_numerator
    return {
        "proposals": count,
        "agreements": match_count,
        "observed_agreement": match_count / count,
        "cohen_kappa": (match_count * count - expected_numerator) / denominator if denominator else None,
        "label_pairs": {left: {right: pairs[left, right] for right in labels} for left in labels},
        "disputed_ids": sorted(proposal for proposal in first if first[proposal] != second[proposal]),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    parser.add_argument("--packet", type=Path, help="JSON object containing the frozen proposal_ids for both reviewers")
    args = parser.parse_args(argv)
    try:
        if args.first.samefile(args.second):
            raise ValueError("supply the two independent review files")
        first, second = load_reviews(args.first), load_reviews(args.second)
        if args.packet:
            packet_bytes = args.packet.read_bytes()
            check_packet_coverage(ReviewPacket.model_validate_json(packet_bytes), first, second)
        report = agreement(first, second)
        if args.packet:
            report["packet_sha256"] = hashlib.sha256(packet_bytes).hexdigest()
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
