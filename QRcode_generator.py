# -*- coding: utf-8 -*-
"""
Created on Thu Feb  2 13:47:59 2023

@author: malonso
"""
import qrcode
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont
from pathlib import Path
import os


projectID = "BinIntMel"
projectID_short = "BIM"

sep = "_"

outputFolder = Path(r"D:\NextCloud\BinIntMel\materials\salivette labels")


# ______________________________

participantIDs = [str(x) for x in range(254, 299)]

allSessions = ["A", "B", "C", "D"]  # ['A','B','C','D']

samples = range(1, 12)  # range(1,12)


# _______________________________
# create

for pID in participantIDs:

    imgList = []

    # create pdf file
    pdfFile = os.path.join(
        outputFolder,
        "participant_" + pID + sep + "-".join(allSessions) + ".pdf",
    )
    print(pdfFile)

    for expSession in allSessions:

        for i in samples:

            # create text for lable
            label = f"{projectID}{sep}{pID}{sep}{expSession}{sep}{i:02d}"

            label_short = f"{projectID_short} {pID}{expSession}{i:02d}"

            print(label)

            # create QR code
            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_H,
                box_size=10,
                border=1,
            )

            qr.add_data(label)

            qr.make(fit=True)

            img = qr.make_image(fill_color="black", back_color="white")
            img = img.convert("RGBA")

            # add padding to the right
            right = 50
            width, height = img.size
            new_width = width + right

            newImg = Image.new(
                "RGBA", (new_width, height), (255, 255, 255, 255)
            )
            newImg.paste(img, (0, 0))

            # create rotated text

            img_2 = Image.new("RGBA", (height, new_width), (255, 255, 255, 0))
            font = ImageFont.load_default()
            font_size = 48
            font = ImageFont.truetype("arial.ttf", font_size)

            draw = ImageDraw.Draw(img_2)
            draw.text((10, width), label_short, fill=(0, 0, 0, 255), font=font)
            rot_im = img_2.rotate(90, expand=True, fillcolor="white")

            # combine
            finalImg = Image.alpha_composite(newImg, rot_im)
            finalImg

            # convert
            finalImg = finalImg.convert("RGB")

            imgList.append(finalImg)

    # add all images to PDF
    imgList[0].save(pdfFile, save_all=True, append_images=imgList[1:])
