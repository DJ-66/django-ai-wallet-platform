"""Hashtag browsing using shared commercial discovery."""

from auctions.services import get_public_hashtag_posts


def get_hashtag_browsing_posts(hashtag):
    return get_public_hashtag_posts(hashtag)
