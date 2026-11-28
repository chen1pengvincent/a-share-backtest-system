#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""通达信（TDX）``gbbq`` 股本变迁 / 除权除息文件解码器.

=====================================================================
一、文件格式（2026-11 在 5,630,499 字节的真实 gbbq 上逐字节实测）
=====================================================================

容器::

    offset 0    uint32 little-endian   记录数 N      （本文件 194155）
    offset 4    N 条定长记录，每条 29 字节，连续存放
    文件长度    4 + 29 * N                           （本文件 5630499，精确吻合）

记录（29 字节）::

    0 .. 23     3 个 8 字节密文分组（加密）
    24 .. 28    5 字节明文

**该文件不是 zlib/bz2/lzma 压缩，也不是明文**，而是 TDX 自有的分组加密。
每个 8 字节分组拆成两个 uint32 ``num`` / ``numold``，用一张 1044 项 uint32
常量表 K 做 16 轮 Feistel 式迭代::

    num    = K[0x11] ^ u32(block, 0)
    numold = u32(block, 4)
    for j in 0x40, 0x3c, ..., 0x04:               # 16 轮
        eax  = K[0x112 + ((num >> 16) & 0xFF)]    # 低 8 位查表
        eax  = (eax + K[0x012 + (num >> 24)]) & 0xFFFFFFFF
        eax ^= K[0x212 + ((num >>  8) & 0xFF)]
        eax  = (eax + K[0x312 + (num & 0xFF)]) & 0xFFFFFFFF
        eax ^= K[j >> 2]
        numold, num = num, (numold ^ eax) & 0xFFFFFFFF
    numold ^= K[0]
    plain8 = pack('<II', numold, num)

算法与常量表取自 pytdx 的 gbbq 读取器（本模块内嵌同一张表，运行时无需
pytdx）::

    https://github.com/rainx/pytdx/blob/master/pytdx/reader/gbbq_reader.py

pytdx 该文件注释给出的原始出处（中文解析）::

    http://blog.csdn.net/fangle6688/article/details/50956609

另有 gitcode 镜像 https://gitcode.com/gh_mirrors/tdx5/tdx/ 等仓库使用相同
读法；若换用别家的字段顺序/定标，应与本模块的实证结果（见第三节）对照。

=====================================================================
二、明文记录布局 ``struct '<B7sIBffff'``（29 字节）
=====================================================================

    ======  ========  ==========  ==============================================
    偏移    类型      字段        说明
    ======  ========  ==========  ==============================================
    0       uint8     market      0=深市, 1=沪市, 2=北交所（本文件分布 116638/69283/8234）
    1       char[7]   code        6 位代码 + NUL 结尾（本文件 194155 条全合法）
    8       uint32    date        YYYYMMDD 整数，如 20120601（本文件 19900301–20261106）
    12      uint8     category    事件类型，见第三节
    13      float32   f1          含义随 category 变化
    17      float32   f2
    21      float32   f3
    25      float32   f4
    ======  ========  ==========  ==============================================

=====================================================================
三、category 语义与字段定标（实证，非猜测）
=====================================================================

category == 1  除权除息（本文件 63877 条）
    f1  每 10 股派息（元，税前）
    f2  配股价（元/股），无配股时为 0
    f3  每 10 股送转股（股）
    f4  每 10 股配股（股）
    除权参考价 = (前收 - f1/10 + f2*f4/10) / (1 + f3/10 + f4/10)
    实证：002304 洋河 2012-06-01 f=[15, 0, 2, 0]
          → (172.00 - 1.5) / 1.2 = 142.0833，TDX 未复权次日开盘 142.08
          公开公告「每 10 股派 15 元转增 2 股」完全一致
          601288 农行 2012-06-20 f=[1.315, 0, 0, 0] → 2.67 - 0.1315 = 2.5385
          公开公告「每股派 0.1315 元」一致

category ∈ {2, 3, 5, 7, 8, 9, 10}  股本类事件（合计 129677 条）
    f1  变动前流通股本（万股）
    f2  变动前总股本（万股）
    f3  变动后流通股本（万股）
    f4  变动后总股本（万股）
    实证：600028 中国石化 2001-11-08 cat=5 (154000, 8670244, 168115.328125,
          8670244) —— 总股本 867.02 亿股不变、流通股由 15.40 亿股变 16.81 亿股；
          002304 洋河 2012-06-01 cat=9 (41052.78, 90000, 49183.36, 108000)，
          总股本 9 亿 → 10.8 亿股，与其当日 cat=1 的「10 转 2」完全自洽；
          000753 漳州发展 2006-09-27 cat=7 回购注销
          (20045.51, 36075.62, 20047.96, 31630.26)，总股本 3.61 亿 → 3.16 亿股。

category == 6  增发新股（67 条）
    f2  发行价（元/股）
    f3  发行数量（万股）
    实证：600641 万业企业 2002-01-29 cat=6 [0, 8.87, 8000, 0]，随后 2002-03-01
          cat=8 显示总股本 36786 → 44786，正好 +8000 万股，互相印证。

category ∈ {11, 12, 13, 14, 15}  少见事件（合计 532 条）
    11 扩缩股 / 12 非流通股缩股 / 13 送认购权证 / 14 送认沽权证（名称沿用
    pytdx 的分类表），15 未见于任何公开资料。这些类别的 f1..f4 语义**未确证**，
    本模块只原样暴露 f1..f4，不做解释（例：000523 广州浪奇 2005-12-30 cat=12
    [0, 0, 0.58, 0]，即非流通股按 0.58:1 缩股；603363 傲农生物 2024-12-26
    cat=15 [0, 0, 20, 0]）。

pytdx 侧沿用的中文类名见 ``CATEGORY_NAMES``。

=====================================================================
四、gbbq.map（本模块不需要）
=====================================================================
``gbbq.map`` 共 6442 行，每行是「10 位数字 + 2 个空格 + CR CR LF」，前 6 位
为代码（唯一），后 4 位多为 9xxx。它与 gbbq 的记录数、日期和、crc32 均无关
（实测仅 1/6329 命中），有 113 个代码只出现在 map、8 个只出现在 gbbq。
解码 gbbq 完全不需要该文件，本模块也不读取它。

=====================================================================
五、用法
=====================================================================
::

    from tdx_gbbq import load, ex_rights_ref

    recs = load('/path/to/gbbq')                 # 194155 条 dict
    for r in load('/path/to/gbbq', code='002304', categories={1}):
        print(r['date_iso'], r['dividend_per10'], r['bonus_per10'], r['allot_per10'])

    r = next(x for x in recs if x['code'] == '002304' and x['date'] == 20120601)
    ex_rights_ref(r, 172.00)                     # -> 142.0833...

命令行::

    python tdx_gbbq.py /path/to/gbbq --stats
    python tdx_gbbq.py /path/to/gbbq --code 002304 --start 2012-01-01 --end 2012-12-31
    python tdx_gbbq.py /path/to/gbbq --code 601288 --json

依赖：Python 3.9+；numpy 可选（装了就走向量化解密，快约 100 倍；没装则用
纯 Python 回退，结果逐位相同）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from typing import Iterator, Sequence

__all__ = [
    "load",
    "iter_records",
    "decode_bytes",
    "validate_file",
    "ex_rights_ref",
    "adjust_factor",
    "CATEGORY_NAMES",
    "MARKET_NAMES",
    "RECORD_STRUCT",
    "GbbqFormatError",
]

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

RECORD_STRUCT = struct.Struct("<B7sIBffff")   # 29 字节
RECORD_SIZE = 29

MARKET_NAMES = {0: "SZ", 1: "SH", 2: "BJ"}

CATEGORY_NAMES = {
    1: "除权除息",
    2: "送配股上市",
    3: "非流通股上市",
    4: "未知",
    5: "股本变化",
    6: "增发新股",
    7: "股份回购",
    8: "增发新股上市",
    9: "转配股上市",
    10: "可转债上市",
    11: "扩缩股",
    12: "非流通股缩股",
    13: "送认购权证",
    14: "送认沽权证",
}
CAPITAL_CATEGORIES = frozenset({2, 3, 5, 7, 8, 9, 10})

# 1044 项 uint32 常量表（pytdx gbbq_reader.py 的 hexdump_keys，原样内嵌）
_KEY_HEX = """
    38A7C21D E06A17E2 D139A240 9CBA46AF 42C6FF05 74EADABB 89B4F844 AC89D7F2
    987FB6BC E4F76B75 05045867 79C86DC6 2B06968C FB86068B BFD6E8E1 87496B36
    C7180279 53257272 13CC040B 90240CDC DB031AD5 2E04855C 7E8EBD02 262DBD06
    1B503499 1BA22404 F28835C8 89EAD5FB 1224BBB5 3B29CA14 A604CEA9 A85802B9
    AAE397A3 A62257BB ADA0225F EB058611 C3EDB13F 39C236D1 4A43C864 4DB06E3A
    7C516DF7 8EC6DFF3 8EA41E74 9DB22205 4D073F96 7F97F963 B9C42B98 75F6D684
    56DC15D3 528B60F3 D60EA9AD 0707E902 8658C232 9C90BCC9 19BFB054 7AF8CCA8
    27638229 EEFB9811 BF352962 919395FC F4F008E4 B23AB45E B3B02E3E 20C1D743
    597DC629 5F69747F B277E10E FA85A1C9 777383B3 CB1C60DB E95369FC B3185915
    0F978A7A C883F549 DC1B3E86 C1954546 E216677F 1235A0BB 27FBCCF8 307E4FC8
    6DAB18B2 0D01CC79 20807BFA 37AA149E 85E825E9 D42D354E 8FD3DEB0 068D1515
    5265E839 03280902 67993D13 BAF3685C 4C89B0E3 6BAE165C 8825F833 0319025B
    297B2A41 2D754948 9BB3B6B3 BFAADF8C 95FE0F13 B87B02BB 52E11C34 C39B8759
    E246CC22 774BD7C4 2C31AA84 7C445188 151ACCAE 409D1F44 97299845 607447A1
    0DA573F0 53FF01F9 F49AF136 07D02DA0 792D8123 25AD4B9C C8BC1255 4DD4BB95
    B1B9BE7D A6E6A053 BA838CDD 7EE94BED BA2842D8 FF986935 CA4E9C9D 57D6CFA0
    895CA2E7 54D2AF4C FB54C4B4 4FC3BAF8 A2586919 790EA80E 3DC804FD 2632C8E1
    028BA71C C39125E5 D849DBDF 195F16F5 A78B1823 04D4BFFB 44C4617C 796EC890
    15B5EB50 87CA7A69 472FAFA8 B5A28A84 C44179E8 DE0CACD0 D56F34C6 CBA776F9
    00244205 267E7B14 86597BDB 1C62D5B7 3EF71744 274BD2C6 6FFFC849 55AD6552
    2D43C233 9B63AB3D 545428E2 0265039A 034B8F64 1A9252DE 32D62BF0 BEBE1D54
    B17C7041 9B9055DA 715521B9 B6689019 5FBCAAB4 550EE681 4CA3BEBC 64D75900
    59BD0F6A 571AA6A0 D51A0A80 D3090673 5A51E2DD 2966ACA0 8629212B 7A6D9E3A
    68D0A3DC A72B85A0 4CD4F0C5 C443E4CF 0C198130 B6F6BE71 F5AC25AA CF429006
    641B4529 FD3AA3B6 0B9D299F FA31B86D D8EC43F5 927E3522 E0C3D309 066171DA
    E8360A19 F62381CB 89E0676E FEB1E647 72635C25 18E0B465 85EFB51B 26239089
    CCEEE301 779563DF C4ACBFE6 37149915 498A9602 91AA1D98 21575E87 96C7B587
    083F5806 5258178F ABA84EA1 7A60B169 5E9CBEE2 D0C51259 DF31EBD2 195496E2
    10118E68 B41A2DD3 2FAB12F7 FEF3A7F7 61FCF77C CBFC878C 6A104029 7B30D60D
    134C71CD 5EAB36A2 F14C05ED 5388E5FF 8E71795D B5AFD367 6DC4446B ABC1A7AA
    38D8701E 08E6D236 7B881196 DBD268D9 FFD8502B 3AA9CC45 1ACACDD2 05C6FCA0
    350CEE98 2B5CB239 6A27128F 97ECCB7B B6C027F6 A7487509 8298CA3A 5DE3960C
    A5D2B36C A4D11FAE 9967B03D D69A7A3E 008BFD45 32F79F28 7C9403DB 64AA4480
    D227AFB3 73875731 EB08D9BA 734D2C77 03BFF50F 473C22DA 3FB9F19A 1B228316
    EEF418FC 08E83B30 1C0450AA 4CE32853 ABDEF85F 32D9E178 7BF1C5A8 CA85B69F
    891F40B8 2C88D7C1 663445D6 46FD7BF3 72A33255 23CFB5B0 79ABA0F1 005CDBEE
    3F51AAAE C0898E47 A5304E4B DDD6AED8 6D401C4E 8EFB0C60 8D541E2F 17B73AED
    DEDC81F5 7285B7A6 39316F47 508443C5 11F36A26 8EBA7F81 9831FD13 6B83C911
    614864FA E3F5392C 1211C16D 4D0313A6 C2E0DFF5 328E5B35 A77F08F7 85270D71
    9DB8CE9C 1EBA773A F6A1A726 9429C020 1065756E EFAA320C 66913A4E 0E74E28A
    FEB6F817 C7A7E4D8 35672EF0 83A89FA6 281340A3 96DC4983 55E185AB BD4DED88
    FA3669A9 77595A9C D0A0B13D EB3116DC 3E297B39 015BD4FF 5CE59EDA F755D53F
    E33B5176 838E40AE E12EE83E F808B7B0 242691AD 824C2E2F 377A34A1 05BD8C9A
    75525CCD 5980CB92 F8B1F8A5 F22C9F4A 59BFEF76 A3744FE1 C97C7F91 D90D1205
    B28ED0E0 BB46D45C 442F656D 7A1C0286 FB7E7DB6 2A57B9DB 80CD02BF E79E3521
    FBBE2813 829FF074 F79255DE F27BF2F2 7DF5A014 0F994D25 F4DC1117 7A776577
    CCBEEF90 88E8FDB2 4E8EF526 FE535D65 A974470B CBE9E871 9595876C FD8694A7
    E5FC2000 1E0A0AE3 851724D4 D0738A11 1E1EEF83 E3D7E1BF CC98076D 70373A8F
    3117554E 60A8C8AB 4F082D37 76E62B58 DD810FD1 6E9AA655 3D808299 9E2D169A
    DF4ECB3B 5DDAA853 08C7FF54 DDC61131 1AB6EBA3 03084AFB B445ECC0 7C0DC6CF
    CB1B7846 888FF46A 15622F17 12E64164 76589678 DB29B56A AEDE6341 6FBE9B37
    6CC9D0EC 1BF67917 9EFE790E B18228F2 0615C2BE 969CE081 80D700DB 95874BC0
    0D91555B 1F862264 74EA1B89 85D2DDF7 9FF1D909 0664FA6D 5972EFCE 66A703D1
    99E8DFAE D7635F60 5FAB6EC5 22C83A94 6A3B0072 F8DB90E7 05DCA289 0F83AA03
    FE42141C 8AE61C9E DBD8D0CA 97216CAD ED0AE0A2 9EECC1FF D1B48A9A ADAB340B
    133FB518 8D859E0D F9FBAC21 2EDD7ADE BF9F7EBD BF84DFF5 FD1EBEE1 1F0FF818
    9D730902 29B75B26 7E447504 4DB1AA2F 3ADB4638 12D14135 912906DF C9986992
    02F24812 A971D2AE 3B236D1C E26B8B75 874A13A7 1F814D29 65530A3A 34CE6DE6
    318D7E4E DD256E76 44823C47 364CB9C4 9BF44F84 431156C2 94537EB0 2E36DAEB
    775FC164 E2CA9FBE 29D80636 53D06F82 19DABC8C 5F4D45E7 21379E90 A6D433A8
    644DECBC 905EFE8E 8BCA177C FFAC96BB 21CF3D24 713BC2A1 746885CF 328E7F63
    39C5E78E A5E0CD3A F59AB8FD 43D44339 088E4576 5FDFE917 545912ED D0E93D6F
    3F02148A 0A479AD1 E7FA4EA1 410050EF 609D4DC1 CA879840 E7B20F76 C09D71EF
    D74693C1 2B9F11B8 F905ACED A7726BF5 119B3E0A 04217D06 D746767B ADAE9D95
    A6476805 ADF5387C C7A55ACA B2CB4818 C1F26255 98363908 80C528B1 06E4FB46
    113C38A1 4F1CFEA1 81B7FCDB 94B07AFE B574F1BB 92AAFFB0 FE1E318B C6BCF04F
    1AFE91C5 7A9C7309 4A329051 018B12C0 20CA3CCB 1483D3C7 7C5A1279 EE561A36
    C409E23E DCE8CEF1 C1A19E99 DA644FCF 1ED62B70 27863ECF BE751C39 9BF95363
    C16B58CC 71D20741 88BB1470 96F168CE 1375FEF4 A0C885A2 67184956 0D07941D
    7461890C 32499D0D 94734AAB 1AE90FE0 BAB64A34 F9331DB3 71C2B864 D70BCB19
    F7BDE069 3E2496B1 C428095F 58AE8AC0 83991964 4D443755 A69BA142 5084B818
    29B52191 582388EB 8F134A24 09EC0F6D 7DAF3EFC F7F39F34 3915C484 03BB7E67
    395F2A2C 6794F4A6 B5023F45 56790C2A 9B257767 C23BCCF2 713B4F83 2A8D8C53
    0D184954 CA580EBE 8B3A5374 FC6F4728 078EC1F5 53D3344B 0805FFE9 1429401B
    57AD77EC E8DADA35 55A77803 564C7CB2 ED3BB561 6591DF41 B45DC9B7 9B138241
    15D7B36E 1CC815B4 F0F33F91 4BA1C890 7891395A 2155DA6A E12CBAC9 3869F6AE
    A82B8CB7 14C13582 35A07847 56C09AA7 7F741464 85F1B748 BC558C6A A4951CCB
    F352F954 61152756 43D02795 E335AA39 DC2338DA EF1F2765 3AABF7CC BB25DB00
    363496D1 F7C4EC44 37427E17 1867C89C 9A5B3908 5C3CF492 F1163188 FA12449E
    79271CC2 0B46ACCD 1F39B89F 9A56340A 8586C2B1 B19B31CE 4757053E A7AE3F3E
    012DC5B9 C1CBBAAB 0A2AD271 E4ECF80A 7185CCA1 CA6EEF9D 8722385D 8081F71A
    6C317B82 86BD7F10 9D89B6F7 AFE4410D 4F972880 34063E19 3A2160ED 5418020F
    2FD5D53B A5870121 381BA699 3228E98D 6F023560 85BD64C4 B0267E68 D1E697B5
    326EB24F EB064C4D C2978E6B 3022C0B4 3D479378 67AC2742 DD5C3C27 ED0A6CE4
    4A0D0FDF 5263A670 7609F02E 58F605B2 DFEEC91F CB1D110C A18B1926 B8102C81
    48FF98EF 30360C01 C54AD9AC 057289C7 3FD64DE0 17BABAB3 D3E81B0C 8CC8DF6B
    FE7EBA91 FDF6A0CB 5919B001 2FD70BA0 620F5FCE 74B8EB42 89B5BECA C9EFDA9A
    BBC6661B E065EED4 3ACED9CC 0EBB8550 414501BA 1B29116F 34115503 DD0CB599
    563A934D 4D956DCE C351E015 543EFF2F A3DA59EC 3D592D62 FC6439D6 7BC88078
    1DD7FDE8 0B5D8AED 1A9D98CB C2EE7847 30AD8F64 A5821223 DAB33ECA 4C857A80
    D59F4620 D6EED1F9 33FA1FC5 9C8EF91E 6651A546 68DCB77F A85ADEE6 18D78C2B
    5DEAA8EC 6B8B48C1 925AC1B1 6A5E3782 224B6AB6 F0401689 16A581F8 D41B2026
    8635E5AD C1016EC9 B5D069C5 0B310851 5D35FC74 F513047A F4571053 5BA4CC8B
    21828215 4B8C3D6B DA9185CB D6CF0580 D0F0CF0D DF7AB499 C7F8D54C 765630E9
    65B65860 C1C0398A 4254BC4A 488BA1D9 5C32057A 1CBB5051 5B7FC775 2D6855E6
    837BC398 FDE6D5B8 DAA83101 78F5608B 1AD2FD51 3447FAAF 23AEE2DE 15A70766
    69359A40 61552598 23542A50 C97DA6CE 74F8190C 8E63E549 2FF91705 FD391555
    F4B091BF 60B7B240 2E7AD368 86C0FC38 88ABB903 8A04051A 9F61AEF2 D3B8A429
    F85143CF 84264A90 6E1327AF 7B52DBF9 00E8AEC0 B56F6403 5720597C F5E165A8
    47C3BDEE 722A85E2 708DEA9D 98D42AD5 70A2E976 A2DAE67C B0F714D9 23B688C0
    B36F4212 F4690C15 81D6F70B B71BDF15 E6756313 53B32043 799034E3 344880D6
    86BB45A2 85DDF823 643BD568 AB995334 C6250A87 73173756 39BA8C0E 39244BCC
    AA98840C 2F27E6E2 AC86345D 1E25AEFD 1EFF3C27 AD26184A 1AE50961 5D835F2C
    DC41A7C6 07555BB5 0B71FE86 E730A1BC 27AF5F24 511ADD20 F6329E3D 646FDC43
    652A80CB 95C4B6F0 E1F3CF6C F2C29CEA 81880C2D D2DA7482 C6A51E98 D3BC71ED
    E20B05DA BB0EFA35 0A2CD5C8 62E7B1AF 95146C83 7DF1CE9F 136BD868 C9A5F587
    2EA58FD7 5CB2C699 37315AA4 D0E243DF C8BEBD10 C0D82263 95461EE7 8CA861E4
    74026CB4 30F30615 11E62A3A 0D3B2FB9 3BB38340 1879FB39 38B7CE4D BAF69EAA
    E18F321C B168DD5C 2C376561 733DC634 56CDEABC 776AA17D 6AF1F978 AF0FD9C2
    AAD3D7A8 2DA86EBC 198396B5 A33EB3B2 5C54AD77 CE1DE5D5 AAB30D36 7A327D5C
    A360668D 84A0BD4F 0FA90989 B8EC148A 2B2B748E 75775A8E B251D026 D6068C9A
    CA31D694 17F014D7 431C820C 0083E675 055C52AB 0C388FA3 357752E8 3E3BCB48
    81E325B1 A9401276 4F16F1CE 3DD72389 44D73F24 7EB74666 C1167A17 B22A99F1
    AC3CC99D C5FE89BE BF2C68BC 2CA7F1C5 2F261ECC D1AF7DAA 7DC5944A 4DC48797
    2D2B6A5E 5EBF3982 18AB8CB9 DC8083A1 D180D265 FE2ECC6A F10284B2 36603724
    4E5E57AD A5C5501A 5EA45C31 B6936057 ACEBED65 3FBFEAC7 08CA1300 93E5E679
    F63720CA B46E399E 834F158B 15CDE78C 9093B085 919BAE21 EF03D0A4 B62AB4C6
    D3070492 54728EEC 2EB3476C CE42067F E05B96F2 488BFA8F 83E24710 A5B730F8
    68B0FD02 746F4871 D7F12EDF A1526176 9947BE0A 2FF8F269 9DAD03FA E684A7CF
    357D8F5F C5A69B21 6635BC58 D589B5E0 9F11F0A8 8A1FC83C 24B2B7F1 6C8ADB3B
    397ACAD0 EF156122 72FDFC02 3DBD7635 9EE1C6D7 2CB259E1 03E0FF7A 8703799F
    61ABCC49 98C241CF 6E9BAA52 9BD008B5 9E23F6C1 39827716 5DD4E1B3 ADA00C58
    F8E26700 6A0B4BD2 6CE1C56B 9DBA3F40 82C528B8 C1607585 EEC4FA04 ED6264B6
    2910674B 9BD66C0E 06626483 CAF02F2D B8F60AD7 D76A1C58 14BE1860 802902CD
    F6B195A5 6D2E279C 08E31FC5 C2077F63 7FDB82C6 C685ACA6 D24CF17F DB1DCF86
    205660C0 24E0C042 0B4E005F 8B7860FE EAEC6D31 934970EB 2A454F92 9B6C1728
    BB89FCC0 0784CCAD 1B85F285 185C3D5A 6054AF03 9D9EE426 D386AA0B 7CA3329C
    C20F3AD4 3E1F5243 A831E970 FC0CB47C F5E3C76F 11ED224C 0C1B82CB 72A49528
    1AD41BE5 C46ED7F1 ECBF252C B89287A8 D2157934 39C0BE0D C8682DF2 D38E0109
    3C489432 6989D5C0 5DE82CE6 A697594B 9AC661B0 9EDB81DC D3F94734 8400CA87
    BE5D6D56 F301023B FFFFFFFF 00000000
"""


class GbbqFormatError(ValueError):
    """文件头/长度与 29 字节记录布局不吻合。"""


# ---------------------------------------------------------------------------
# 密钥表与解密
# ---------------------------------------------------------------------------

def _key_bytes() -> bytes:
    return bytes.fromhex("".join(_KEY_HEX.split()))


_KEYS = None


def _keys() -> tuple:
    """1044 个 uint32 的元组（只解析一次）。"""
    global _KEYS
    if _KEYS is None:
        raw = _key_bytes()
        if len(raw) % 4:
            raise GbbqFormatError(f"密钥表长度 {len(raw)} 不是 4 的倍数")
        _KEYS = struct.unpack(f"<{len(raw) // 4}I", raw)
    return _KEYS


def _decrypt_group(k: Sequence[int], num: int, numold: int) -> tuple:
    """解密一个 8 字节分组，返回 (numold, num)。"""
    for j in range(0x40, 0, -4):
        eax = k[0x112 + ((num >> 16) & 0xFF)]
        eax = (eax + k[0x012 + (num >> 24)]) & 0xFFFFFFFF
        eax ^= k[0x212 + ((num >> 8) & 0xFF)]
        eax = (eax + k[0x312 + (num & 0xFF)]) & 0xFFFFFFFF
        eax ^= k[j >> 2]
        numold, num = num, (numold ^ eax) & 0xFFFFFFFF
    return numold ^ k[0], num


def _decode_python(raw: bytes, count: int) -> list:
    """纯 Python 解密，返回 (market, code, date, cat, f1, f2, f3, f4) 元组列表。"""
    k = _keys()
    rows = []
    unpack = RECORD_STRUCT.unpack_from
    base = 4
    for i in range(count):
        off = base + i * RECORD_SIZE
        buf = bytearray(raw[off:off + 24])
        for blk in (0, 8, 16):
            num = k[0x11] ^ int.from_bytes(buf[blk:blk + 4], "little")
            numold = int.from_bytes(buf[blk + 4:blk + 8], "little")
            numold, num = _decrypt_group(k, num, numold)
            buf[blk:blk + 4] = numold.to_bytes(4, "little")
            buf[blk + 4:blk + 8] = num.to_bytes(4, "little")
        buf += raw[off + 24:off + RECORD_SIZE]
        market, code, date, cat, f1, f2, f3, f4 = unpack(buf, 0)
        rows.append((market, code.split(b"\x00", 1)[0].decode("ascii"), date, cat, f1, f2, f3, f4))
    return rows


def _decode_numpy(raw: bytes, count: int) -> list:
    """numpy 向量化解密（与 ``_decode_python`` 逐位一致，快约 100 倍）。"""
    import numpy as np

    k = np.frombuffer(_key_bytes(), dtype="<u4")
    body = np.frombuffer(raw, dtype=np.uint8, count=count * RECORD_SIZE, offset=4).reshape(count, RECORD_SIZE)
    enc = np.ascontiguousarray(body[:, :24]).reshape(-1, 8).view("<u4")

    num = enc[:, 0] ^ k[0x11]
    numold = enc[:, 1].copy()
    for j in range(0x40, 0, -4):
        eax = k[0x112 + ((num >> 16) & 0xFF)]
        eax = eax + k[0x012 + (num >> 24)]
        eax = eax ^ k[0x212 + ((num >> 8) & 0xFF)]
        eax = eax + k[0x312 + (num & 0xFF)]
        eax = eax ^ k[j >> 2]
        numold, num = num, numold ^ eax
    numold = numold ^ k[0]

    plain_u32 = np.empty((enc.shape[0], 2), dtype="<u4")
    plain_u32[:, 0] = numold
    plain_u32[:, 1] = num
    plain = np.concatenate([plain_u32.view(np.uint8).reshape(count, 24), body[:, 24:]], axis=1)

    dtype = np.dtype([
        ("market", "u1"), ("code", "S7"), ("date", "<u4"), ("category", "u1"),
        ("f1", "<f4"), ("f2", "<f4"), ("f3", "<f4"), ("f4", "<f4"),
    ])
    arr = plain.view(dtype).ravel()
    markets = arr["market"].tolist()
    codes = arr["code"].tolist()
    dates = arr["date"].tolist()
    cats = arr["category"].tolist()
    f1s, f2s, f3s, f4s = (arr[name].tolist() for name in ("f1", "f2", "f3", "f4"))
    return [
        (m, c.split(b"\x00", 1)[0].decode("ascii"), d, cat, a, b, cc, dd)
        for m, c, d, cat, a, b, cc, dd in zip(markets, codes, dates, cats, f1s, f2s, f3s, f4s)
    ]


def _has_numpy() -> bool:
    try:
        import numpy  # noqa: F401
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------
# 记录构造
# ---------------------------------------------------------------------------

def _round(x: float, nd: int = 6) -> float:
    return round(x, nd)


def _iso(date: int) -> str:
    return f"{date // 10000:04d}-{date // 100 % 100:02d}-{date % 100:02d}"


def _make_record(market: int, code: str, date: int, category: int,
                 f1: float, f2: float, f3: float, f4: float) -> dict:
    """把一条原始记录转成带可读字段的 dict。"""
    rec = {
        "market": market,
        "market_name": MARKET_NAMES.get(market, "?"),
        "code": code,
        "date": date,
        "date_iso": _iso(date),
        "category": category,
        "category_name": CATEGORY_NAMES.get(category, f"未知({category})"),
        "f1": f1,
        "f2": f2,
        "f3": f3,
        "f4": f4,
    }
    if category == 1:
        # 除权除息：每 10 股派息 / 配股价 / 每 10 股送转 / 每 10 股配股
        rec.update(
            dividend_per10=_round(f1),
            allot_price=_round(f2),
            bonus_per10=_round(f3),
            allot_per10=_round(f4),
            cash_per_share=_round(f1 / 10.0),
            share_factor=_round(1.0 + (f3 + f4) / 10.0),
        )
    elif category in CAPITAL_CATEGORIES:
        # 股本类：前/后 流通与总股本（万股）
        rec.update(
            float_before_wan=_round(f1),
            total_before_wan=_round(f2),
            float_after_wan=_round(f3),
            total_after_wan=_round(f4),
        )
    elif category == 6:
        # 增发新股：发行价（元/股）、发行数量（万股）
        rec.update(issue_price=_round(f2), issue_shares_wan=_round(f3))
    return rec


# ---------------------------------------------------------------------------
# 公共 API
# ---------------------------------------------------------------------------

def _read_header(path: str) -> tuple:
    with open(path, "rb") as fh:
        head = fh.read(4)
        if len(head) < 4:
            raise GbbqFormatError(f"{path}: 文件不足 4 字节")
        count = struct.unpack("<I", head)[0]
        import os
        size = os.fstat(fh.fileno()).st_size
    expected = 4 + count * RECORD_SIZE
    if size != expected:
        raise GbbqFormatError(
            f"{path}: 头部记录数 {count} 需要 {expected} 字节 (4 + {count}*29)，"
            f"实际 {size} 字节；不是标准的 29 字节/记录 gbbq"
        )
    return count, size


def decode_bytes(raw: bytes, *, use_numpy: bool | None = None) -> list:
    """解码内存中的整个 gbbq 文件内容，返回 dict 列表。"""
    if len(raw) < 4:
        raise GbbqFormatError("内容不足 4 字节")
    count = struct.unpack("<I", raw[:4])[0]
    expected = 4 + count * RECORD_SIZE
    if len(raw) != expected:
        raise GbbqFormatError(
            f"头部记录数 {count} 需要 {expected} 字节，实际 {len(raw)} 字节"
        )
    if use_numpy is None:
        use_numpy = _has_numpy()
    rows = _decode_numpy(raw, count) if use_numpy else _decode_python(raw, count)
    return [_make_record(*row) for row in rows]


def load(path: str, *, code: str | None = None,
         start: int | str | None = None, end: int | str | None = None,
         categories: Sequence[int] | int | None = None,
         use_numpy: bool | None = None) -> list:
    """读取 gbbq，返回 dict 列表（每条含 code/date/category 与可读字段）。

    参数
    ----
    path         gbbq 文件路径
    code         只保留该 6 位代码（可带 .SH/.SZ 后缀）
    start, end   日期过滤（含），支持 20120601 或 '2012-06-01'
    categories   只保留这些 category（int 或可迭代）
    use_numpy    默认自动：装了 numpy 走向量化，否则纯 Python
    """
    count, _size = _read_header(path)
    with open(path, "rb") as fh:
        raw = fh.read()
    records = decode_bytes(raw, use_numpy=use_numpy)
    return _filter(records, code, start, end, categories)


def _norm_date(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return int(text.replace("-", ""))
    return int(text)


def _norm_code(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    for sep in (".", "_", " "):
        if sep in text:
            text = text.split(sep)[0]
    return text


def _filter(records: list, code=None, start=None, end=None, categories=None) -> list:
    code = _norm_code(code)
    start = _norm_date(start)
    end = _norm_date(end)
    if categories is not None:
        if isinstance(categories, int):
            categories = (categories,)
        categories = {int(c) for c in categories}
    if code is None and start is None and end is None and categories is None:
        return records
    out = []
    for rec in records:
        if code is not None and rec["code"] != code:
            continue
        if start is not None and rec["date"] < start:
            continue
        if end is not None and rec["date"] > end:
            continue
        if categories is not None and rec["category"] not in categories:
            continue
        out.append(rec)
    return out


def iter_records(path: str, chunk: int = 50000, *, use_numpy: bool | None = None) -> Iterator[dict]:
    """流式逐条产出记录（内存占用恒定），用于全量扫描。"""
    count, _size = _read_header(path)
    if use_numpy is None:
        use_numpy = _has_numpy()
    decode = _decode_numpy if use_numpy else _decode_python
    with open(path, "rb") as fh:
        fh.seek(4)
        done = 0
        while done < count:
            take = min(chunk, count - done)
            blob = fh.read(take * RECORD_SIZE)
            if len(blob) != take * RECORD_SIZE:
                raise GbbqFormatError(f"{path}: 在记录 {done} 处提前结束")
            for row in decode(blob, take):
                yield _make_record(*row)
            done += take


def ex_rights_ref(rec: dict, prev_close: float) -> float:
    """category=1 记录的除权（息）参考价。

    参考价 = (前收 - 每股派息 + 每股配股价 * 每股配股) / (1 + 每股送转 + 每股配股)
    """
    if rec.get("category") != 1:
        raise ValueError(f"仅 category=1 可算参考价，得到 {rec.get('category')}")
    dividend = rec["f1"] / 10.0
    allot_price = rec["f2"]
    bonus = rec["f3"] / 10.0
    allot = rec["f4"] / 10.0
    return (prev_close - dividend + allot_price * allot) / (1.0 + bonus + allot)


def adjust_factor(rec: dict, prev_close: float) -> float:
    """前收 / 除权参考价，即引擎里一步跳变的复权因子。"""
    return prev_close / ex_rights_ref(rec, prev_close)


def validate_file(path: str, *, use_numpy: bool | None = None) -> dict:
    """结构自检：返回记录数、长度校验、日期/代码合法性、分布等统计。"""
    import os
    from collections import Counter

    count, size = _read_header(path)
    with open(path, "rb") as fh:
        raw = fh.read()
    digest = hashlib.sha256(raw).hexdigest()
    if use_numpy is None:
        use_numpy = _has_numpy()
    rows = _decode_numpy(raw, count) if use_numpy else _decode_python(raw, count)

    markets = Counter()
    cats = Counter()
    bad_dates = []
    bad_codes = []
    dates = []
    codes = set()
    for market, code, date, cat, f1, f2, f3, f4 in rows:
        markets[market] += 1
        cats[cat] += 1
        codes.add(code)
        dates.append(date)
        if not (len(code) == 6 and code.isdigit()):
            bad_codes.append(code)
        y, m, d = date // 10000, date // 100 % 100, date % 100
        if not (1990 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31):
            bad_dates.append(date)
    dates.sort()
    return {
        "path": os.path.abspath(path),
        "size": size,
        "sha256": digest,
        "header_count": count,
        "decoded_count": len(rows),
        "size_check": f"4 + {count} * 29 = {4 + count * 29} == {size}",
        "count_matches_header": len(rows) == count,
        "date_range": [dates[0], dates[-1]] if dates else None,
        "distinct_codes": len(codes),
        "invalid_dates": len(bad_dates),
        "invalid_codes": len(bad_codes),
        "markets": {MARKET_NAMES.get(k, str(k)): v for k, v in sorted(markets.items())},
        "categories": dict(sorted(cats.items())),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _fmt(rec: dict) -> str:
    base = f"{rec['date_iso']}  {rec['market_name']}{rec['code']}  cat={rec['category']:<2} {rec['category_name']}"
    if rec["category"] == 1:
        detail = (f"派息/10股={rec['dividend_per10']:g} 送转/10股={rec['bonus_per10']:g} "
                  f"配股/10股={rec['allot_per10']:g} 配股价={rec['allot_price']:g}")
    elif rec["category"] in CAPITAL_CATEGORIES:
        detail = (f"流通 {rec['float_before_wan']:g}→{rec['float_after_wan']:g} 万股  "
                  f"总股本 {rec['total_before_wan']:g}→{rec['total_after_wan']:g} 万股")
    elif rec["category"] == 6:
        detail = f"增发价={rec['issue_price']:g} 数量={rec['issue_shares_wan']:g} 万股"
    else:
        detail = f"f1..f4={rec['f1']:g}/{rec['f2']:g}/{rec['f3']:g}/{rec['f4']:g}"
    return f"{base}  {detail}"


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="解码通达信 gbbq（股本变迁/除权除息）")
    parser.add_argument("path", help="gbbq 文件路径")
    parser.add_argument("--code", help="只看某只 6 位代码")
    parser.add_argument("--start", help="起始日期，20120601 或 2012-06-01")
    parser.add_argument("--end", help="结束日期")
    parser.add_argument("--category", type=int, action="append", help="只看某类 category（可多次）")
    parser.add_argument("--stats", action="store_true", help="只打印结构与分布统计")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出记录")
    parser.add_argument("--pure-python", action="store_true", help="强制纯 Python 解密（对照用）")
    args = parser.parse_args(argv)

    use_numpy = False if args.pure_python else None
    if args.stats:
        print(json.dumps(validate_file(args.path, use_numpy=use_numpy), ensure_ascii=False, indent=2))
        return 0

    records = load(args.path, code=args.code, start=args.start, end=args.end,
                   categories=args.category, use_numpy=use_numpy)
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
    else:
        print(f"# {len(records)} 条记录")
        for rec in records:
            print(_fmt(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
