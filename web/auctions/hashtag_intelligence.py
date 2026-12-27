
"""Configuration-backed hashtag discovery for approved platform listings."""

import hashlib

from django.db.models import Q
from django.contrib.auth import get_user_model

from .models import Auction


# ID and normalized-title fingerprints prevent stale listing reuse.
# Format: fingerprint, proposed creator, topical group.
LISTINGS = {
    19: ("7511e981635b6bb7", "", "swim"),
    20: ("909236e3365a429d", "", "clean"),
    21: ("9d15df8f779c26ac", "", "luxury"),
    22: ("f9129fe78f40ac41", "", "melanin"),
    23: ("51c8e685efe7c41b", "", "asian"),
    24: ("2564acbfe4cffdbf", "", "blonde"),
    25: ("6a6d77bbc2150b4a", "clara", "selfie"),
    26: ("2ed9b48aad221f34", "clara", "summer"),
    27: ("fb76b3f8bcfde4a4", "mika", "clean"),
    28: ("11724e60908fad46", "", "coquette"),
    29: ("a0a7267fd71ad670", "", "redhead"),
    30: ("9cc6cef84f7fbd1a", "", "general"),
    33: ("e4c69997bcdb353e", "alana", "melanin"),
    34: ("3deff3ed6f91a92e", "claire", "general"),
    35: ("d098d011117e12ed", "emilia", "general"),
    36: ("3995cf03da5b4d48", "evelyn", "redhead"),
    37: ("1b69b3ca63ca684a", "fay", "golden"),
    38: ("a56045c3d9ecef8c", "", "gaming"),
    39: ("54d953ec8c13a32e", "hazel", "curly"),
    40: ("12a554c10d825c42", "jaana", "general"),
    41: ("231d5b9df1c0d751", "jemma", "general"),
    42: ("8ec6c171cbb393fc", "kat", "digital"),
    43: ("cd760183222ca5f7", "kat", "selfie"),
    44: ("0c831c25fc688758", "kat", "summer"),
    45: ("c3cdb8f2fad29bb5", "kayla", "selfie"),
    46: ("b21bea7d9e86a128", "kayla", "summer"),
    47: ("99548e99f89cdea1", "kendal", "selfie"),
    48: ("23bf1050e8e5c8dc", "kendal", "summer"),
    49: ("d4afaf9c488e3426", "kira", "korean"),
    50: ("6f2a5b11d2605df3", "livia", "curvy"),
    51: ("9b3fb8e5367e86aa", "lizzy", "selfie"),
    52: ("f84e51484af27acd", "lizzy", "summer"),
    53: ("473dda0c2a0ea7ab", "mandi", "med"),
    54: ("9d90ed58f1b7a461", "maya", "latina"),
    55: ("1791734b70fa339c", "mia", "clean"),
    56: ("d35b08ed643a8a98", "molly", "redhead"),
    57: ("bd4d16f9983aecfa", "natalia", "general"),
    58: ("528197b2dc596d34", "", "latina"),
    59: ("28f7d1a830ac5040", "nyra", "emerald"),
    60: ("3ce799e53e500664", "peg", "luxury"),
    61: ("19d4f48985800c9a", "", "academic"),
    62: ("453c9afe7a1af788", "", "general"),
    63: ("85f824edbf036b52", "scarlett", "general"),
    64: ("2ef2e91075e2197f", "skye", "general"),
    65: ("4060c9f704554928", "sophie", "blonde"),
    66: ("7ad19bce4b50b74c", "", "swim"),
    67: ("cfdc9e460bc5b671", "vale", "blonde"),
    68: ("faa48eae09e7a77b", "vespa", "melanin"),
    69: ("fb3fefe4b8196e10", "yara", "tribal"),
    70: ("e1a5f3463f74dfea", "yuna", "general"),
    76: ("455d07f12182a4f3", "lya", "latina"),
    77: ("b37fd6e439434d45", "nyla", "curvy"),
    78: ("2cbf5d87de69f7ea", "elara", "curvy"),
}

TOPICS = {
    "general": "aiinfluencer digitalcreator creatorlife photography lifestyle",
    "swim": "bikini swimwear beachlife beachwear summervibes",
    "clean": "cleangirl softaesthetic minimalstyle beauty ugc",
    "luxury": "luxurystyle elegance polishedstyle fashion ugc",
    "melanin": "melaninbeauty beauty portraitphotography fashion aiinfluencer",
    "asian": "asianstyle fashion beauty ugc aiinfluencer",
    "blonde": "blondestyle beauty fashion portrait aiinfluencer",
    "selfie": "selfie photography lifestyle ugc contentcreation",
    "summer": "summervibes vacation beachlife lifestyle contentcreation",
    "coquette": "coquette romanticstyle pastelstyle fashion beauty",
    "redhead": "redhead hairinspiration beauty creativeportrait aiinfluencer",
    "golden": "goldengirl beauty elegance fashion ugc",
    "gaming": "gaming gamergirl gamingcommunity geekculture aiinfluencer",
    "curly": "redhead curlyhair hairinspiration creativeportrait aiinfluencer",
    "digital": "contentcreation digitalcreator digitalassets photography ugc",
    "korean": "koreanstyle kfashion softaesthetic beauty ugc",
    "curvy": "curvystyle bodypositivity fashion beauty aiinfluencer",
    "med": "mediterraneanstyle mediterraneanvibes fashion beauty ugc",
    "latina": "latinastyle curvystyle beauty fashion aiinfluencer",
    "emerald": "emeraldstyle fashion beauty creativeportrait aiinfluencer",
    "academic": "professorstyle academicstyle smartstyle portrait aiinfluencer",
    "tribal": "tribalstyle fashion creativeportrait beauty aiinfluencer",
}


def title_fingerprint(title):
    normalized = " ".join(title.split()).casefold()
    return hashlib.sha256(normalized.encode()).hexdigest()[:16]


def eligible_feed(name):
    return bool(name and not name.isdecimal() and name != "auctions")


def auction_overlay(name):
    """Return only approved matching listing identities."""
    result = Q(pk__in=[])

    if not eligible_feed(name):
        return result

    creator_candidates = {
        creator for _, creator, _ in LISTINGS.values() if creator
    }

    verified_creator = False

    if name in creator_candidates:
        verified_creator = (
            get_user_model().objects.filter(
                username__iexact=name,
                is_active=True,
                profile__is_platform_account=True,
            ).filter(
                Q(profile__is_ai_creator=True)
                | Q(profile__is_ai_influencer=True)
            ).count() == 1
        )

    candidates = {
        pk: fingerprint
        for pk, (fingerprint, creator, group) in LISTINGS.items()
        if name in TOPICS[group].split()
        or (verified_creator and creator == name)
    }

    for pk, title in Auction.objects.filter(
        pk__in=candidates
    ).values_list("pk", "title"):
        if title_fingerprint(title) == candidates[pk]:
            result |= Q(pk=pk, title=title)

    return result


CTA = {'en': ('Share FANZ Tech. Earn with the 50/50 sales model!',
        'Connect businesses. Earn 50/50 on eligible sales!',
        'Work from home. Build your own FNR Biz. Think 50/50!',
        'Your network. Your business. Your 50/50 opportunity!',
        'Promote FANZ Tech. Share in the revenue — 50/50!',
        'Be your own boss. Explore the FNR 50/50 sales model!',
        'Turn connections into income opportunities — FNR 50/50!',
        'Build your digital business. Discover FNR 50/50!'),
 'es': ('Comparte FANZ Tech. ¡Gana con el modelo 50/50!',
        'Conecta negocios. ¡Gana 50/50 en ventas elegibles!',
        'Trabaja desde casa. ¡Crea tu negocio FNR 50/50!',
        'Tu red. Tu negocio. ¡Tu oportunidad 50/50!',
        'Promueve FANZ Tech. ¡Comparte los ingresos 50/50!',
        'Sé tu propio jefe. ¡Explora el modelo FNR 50/50!',
        'Convierte contactos en oportunidades de ingresos — FNR 50/50',
        'Crea tu negocio digital. ¡Descubre FNR 50/50!'),
 'pt': ('Compartilhe FANZ Tech. Ganhe com o modelo 50/50!',
        'Conecte empresas. Ganhe 50/50 nas vendas elegíveis!',
        'Trabalhe em casa. Crie seu negócio FNR 50/50!',
        'Sua rede. Seu negócio. Sua oportunidade 50/50!',
        'Promova FANZ Tech. Compartilhe a receita 50/50!',
        'Seja seu próprio chefe. Explore o modelo FNR 50/50!',
        'Transforme contatos em oportunidades de renda — FNR 50/50!',
        'Crie seu negócio digital. Descubra FNR 50/50!')}


def fnr_cta(name, page, language):
    language = (language or "en").lower().split("-")[0]
    choices = CTA.get(language, CTA["en"])
    digest = hashlib.sha256(f"{name}:{page}".encode()).digest()
    return choices[int.from_bytes(digest[:4], "big") % len(choices)]



def with_creator_hashtag(tags, user):
    """Replace one tag on new eligible platform AI publications."""
    import re
    from django.conf import settings

    result = list(tags)

    if not getattr(settings, "HASHTAG_INTELLIGENCE_V1_ENABLED", False):
        return result

    profile = getattr(user, "profile", None)

    if not (
        getattr(user, "is_active", False)
        and profile
        and getattr(profile, "is_platform_account", False)
        and (
            getattr(profile, "is_ai_creator", False)
            or getattr(profile, "is_ai_influencer", False)
        )
    ):
        return result

    name = user.username.lower()

    if (
        not re.fullmatch(r"[a-z0-9_]{2,50}", name)
        or name != name.strip("_")
        or name.isdecimal()
        or name == "fanz"
    ):
        return result

    if (
        len(result) not in (5, 6)
        or any(not isinstance(tag, str) for tag in result)
        or len({tag.lower() for tag in result}) != len(result)
    ):
        return result

    if name in {tag.lower() for tag in result}:
        return result

    # Preserve FANZ and replace the last available topical/rotating tag.
    for index in range(len(result) - 1, -1, -1):
        if result[index].lower() != "fanz":
            result[index] = name
            break

    return result
