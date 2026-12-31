// SPDX-License-Identifier: Apache-2.0
// Receive only projected integer arguments from the comparison.
#include <limits.h>
#include <stdio.h>
#include "journal.c"

_Static_assert(UINT_MAX == 4294967295U, "u32 requires 32-bit unsigned int");

int main(void)
{
    unsigned int kind, a, b, c, d, e;
    int count;
    while ((count = scanf("%u%u%u%u%u%u", &kind, &a, &b, &c, &d, &e)) != EOF) {
        if (count != 6) {
            return 1;
        }
        int verdict;
        if (kind == 1 && b <= 1U) {
            verdict = AcceptBatch(a, b, c, d, e);
        } else if (kind == 2 && a <= 1U && c <= 1U && d <= 1U && e <= 1U) {
            verdict = AcceptResult(a, b, c, d, e);
        } else if (kind == 3 && b <= 3U) {
            unsigned int code = BatchCode(a, b >> 1, b & 1U, c, d, e);
            if (code > 4U) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind >= 4 && kind <= 7 && (a | b | c | d | e) <= 1U) {
            switch (kind) {
                case 4: verdict = CanResume(a, b); break;
                case 5: verdict = CanEdit(a, b, c); break;
                case 6: verdict = InspectHead(a, b, c); break;
                default: verdict = CanReuse(a, b, c, d, e); break;
            }
        } else if ((kind == 8 || kind == 9) && (a | b | c | d) <= 1U && e == 0) {
            unsigned int code = kind == 8 ? PrefixCode(a, b, c, d) : BranchCode(a, b, c, d);
            if (code > (kind == 8 ? 2U : 4U)) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind == 10 && (b | c) <= 1U && d == 0 && e == 0) {
            unsigned int code = RecoveryCode(a, b, c);
            if (code > 7U) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind == 11 && b <= 1U && (c | d | e) == 0) {
            unsigned int code = Dispatch(a, b);
            if (code > 3U) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind == 12 && (c | d) <= 1U && e == 0) {
            unsigned int code = Advance(a, b, c, d);
            if (code > 5U) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind == 13 && (c | d | e) == 0) {
            unsigned int code = AdvanceReceipt(a, b);
            if (code > 4U) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind >= 14 && kind <= 17 && (a | b | c | d | e) <= 1U) {
            unsigned int code;
            switch (kind) {
                case 14: code = AllowIgnore(a, b, c, d, e); break;
                case 15: code = ReservedPath(a, b, c, d); break;
                case 16: code = IncomingCode(a, b, c); break;
                default: code = CheckoutCode(a, b, c, d, e); break;
            }
            if (code > (kind <= 15 ? 1U : kind == 16 ? 2U : 5U)) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind == 18 && b <= 3U && c <= 15U && (d | e) == 0) {
            unsigned int code = ShapeCode(a, b >> 1, b & 1U, c >> 3, (c >> 2) & 1U,
                                          (c >> 1) & 1U, c & 1U);
            if (code > 4U) {
                return 1;
            }
            verdict = (int)code;
        } else if (kind == 19 && (a | b) <= 1U && (d | e) == 0) {
            verdict = NameChar(a, b, c);
        } else if (kind == 20 && a <= 1U && (c | d | e) == 0) {
            verdict = NameWidth(a, b);
        } else {
            return 1;
        }
        if ((kind < 8 && kind != 3 && verdict != 0 && verdict != 1) ||
            printf("%d\n", verdict) < 0) {
            return 1;
        }
    }
    return ferror(stdin) || fflush(stdout) == EOF;
}
