# 30 bills to check by hand

For a pharmacist or accountant. Please calculate each bill in your own way and compare the amounts. All prices are made up. Written by `tools/billing/write_golden_bills.py`.

Status: **not checked yet.** Name and date of the check: ______________

The rules that the program follows. Please also say if one of them is wrong:

1. Loose units: price of the pack x units / pack size, cut after two decimals, so never above the MRP.
2. Line discount first, then the line's share of a discount on the bill. Both before GST.
3. Counter sale: GST is inside the price. CGST and SGST are each rounded to the paisa and always equal.
4. Another state: IGST instead of CGST and SGST.
5. The amount to pay is rounded to the nearest rupee; 50 paise go up.

## Bill 1: one medicine, whole strips, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 15 | 30.91 | 5% | 0% | 29.43 | 0.74 | 0.74 | 0.00 | 30.91 |

Sum ₹30.91, round off ₹0.09, **to pay ₹31.00**

## Bill 7: one medicine, whole strips, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 30 | 30.91 | 5% | 5% | 55.93 | 1.40 | 1.40 | 0.00 | 58.73 |

Sum ₹58.73, round off ₹0.27, **to pay ₹59.00**

## Bill 14: one medicine, whole strips, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹1.27.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 45 | 23.55 | 5% | 10% | 62.31 | 1.56 | 1.56 | 0.00 | 65.43 |

Sum ₹65.43, round off ₹-0.43, **to pay ₹65.00**

## Bill 21: loose tablets, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 1 | 30.91 | 5% | 0% | 1.96 | 0.05 | 0.05 | 0.00 | 2.06 |
| Amoxicillin 500, strip of 10 | 1 | 113.10 | 5% | 0% | 10.77 | 0.27 | 0.27 | 0.00 | 11.31 |

Sum ₹13.37, round off ₹-0.37, **to pay ₹13.00**

## Bill 27: loose tablets, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 2 | 30.91 | 5% | 5% | 3.73 | 0.09 | 0.09 | 0.00 | 3.91 |
| Amoxicillin 500, strip of 10 | 3 | 113.10 | 5% | 12.5% | 28.27 | 0.71 | 0.71 | 0.00 | 29.69 |

Sum ₹33.60, round off ₹0.40, **to pay ₹34.00**

## Bill 34: loose tablets, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹0.82.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 7 | 23.55 | 5% | 10% | 9.69 | 0.24 | 0.24 | 0.00 | 10.17 |
| Amoxicillin 500, strip of 10 | 4 | 86.17 | 5% | 10% | 30.39 | 0.76 | 0.76 | 0.00 | 31.91 |

Sum ₹42.08, round off ₹-0.08, **to pay ₹42.00**

## Bill 41: two rates of GST, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Amoxicillin 500, strip of 10 | 10 | 113.10 | 5% | 0% | 107.72 | 2.69 | 2.69 | 0.00 | 113.10 |
| Sunscreen 50 g | 1 | 399.00 | 18% | 0% | 338.14 | 30.43 | 30.43 | 0.00 | 399.00 |

Sum ₹512.10, round off ₹-0.10, **to pay ₹512.00**

## Bill 47: two rates of GST, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Amoxicillin 500, strip of 10 | 15 | 113.10 | 5% | 5% | 153.49 | 3.84 | 3.84 | 0.00 | 161.17 |
| Sunscreen 50 g | 1 | 399.00 | 18% | 12.5% | 295.86 | 26.63 | 26.63 | 0.00 | 349.12 |

Sum ₹510.29, round off ₹-0.29, **to pay ₹510.00**

## Bill 54: two rates of GST, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹12.84.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Amoxicillin 500, strip of 10 | 20 | 86.17 | 5% | 10% | 152.01 | 3.80 | 3.80 | 0.00 | 159.61 |
| Sunscreen 50 g | 2 | 270.50 | 18% | 10% | 477.16 | 42.94 | 42.94 | 0.00 | 563.04 |

Sum ₹722.65, round off ₹0.35, **to pay ₹723.00**

## Bill 61: medicine and tax-free goods, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 15 | 30.91 | 5% | 0% | 29.43 | 0.74 | 0.74 | 0.00 | 30.91 |
| Sanitary pads, tax-free | 1 | 49.00 | 0% | 0% | 49.00 | 0.00 | 0.00 | 0.00 | 49.00 |
| Condoms, tax-free | 1 | 99.00 | 0% | 0% | 99.00 | 0.00 | 0.00 | 0.00 | 99.00 |

Sum ₹178.91, round off ₹0.09, **to pay ₹179.00**

## Bill 67: medicine and tax-free goods, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 5 | 30.91 | 5% | 5% | 9.32 | 0.23 | 0.23 | 0.00 | 9.78 |
| Sanitary pads, tax-free | 2 | 49.00 | 0% | 12.5% | 85.75 | 0.00 | 0.00 | 0.00 | 85.75 |
| Condoms, tax-free | 1 | 99.00 | 0% | 5% | 94.05 | 0.00 | 0.00 | 0.00 | 94.05 |

Sum ₹189.58, round off ₹0.42, **to pay ₹190.00**

## Bill 74: medicine and tax-free goods, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹5.25.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 10 | 23.55 | 5% | 10% | 13.85 | 0.35 | 0.35 | 0.00 | 14.55 |
| Sanitary pads, tax-free | 3 | 39.20 | 0% | 10% | 103.72 | 0.00 | 0.00 | 0.00 | 103.72 |
| Condoms, tax-free | 2 | 79.20 | 0% | 10% | 139.71 | 0.00 | 0.00 | 0.00 | 139.71 |

Sum ₹257.98, round off ₹0.02, **to pay ₹258.00**

## Bill 81: only wellness, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Shampoo 180 ml | 1 | 169.00 | 5% | 0% | 160.96 | 4.02 | 4.02 | 0.00 | 169.00 |
| Baby diapers | 1 | 699.00 | 5% | 0% | 665.72 | 16.64 | 16.64 | 0.00 | 699.00 |
| Disinfectant 500 ml | 1 | 245.00 | 18% | 0% | 207.62 | 18.69 | 18.69 | 0.00 | 245.00 |

Sum ₹1113.00, round off ₹0.00, **to pay ₹1113.00**

## Bill 87: only wellness, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Shampoo 180 ml | 2 | 169.00 | 5% | 5% | 305.80 | 7.65 | 7.65 | 0.00 | 321.10 |
| Baby diapers | 1 | 699.00 | 5% | 12.5% | 582.50 | 14.56 | 14.56 | 0.00 | 611.62 |
| Disinfectant 500 ml | 2 | 245.00 | 18% | 5% | 394.50 | 35.50 | 35.50 | 0.00 | 465.50 |

Sum ₹1398.22, round off ₹-0.22, **to pay ₹1398.00**

## Bill 94: only wellness, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹29.12.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Shampoo 180 ml | 3 | 128.76 | 5% | 10% | 340.70 | 8.52 | 8.52 | 0.00 | 357.74 |
| Baby diapers | 2 | 532.57 | 5% | 10% | 939.45 | 23.49 | 23.49 | 0.00 | 986.43 |
| Disinfectant 500 ml | 1 | 166.10 | 18% | 10% | 146.50 | 13.19 | 13.19 | 0.00 | 172.88 |

Sum ₹1517.05, round off ₹-0.05, **to pay ₹1517.00**

## Bill 101: wellness and medicine, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Insulin vial | 1 | 178.45 | 5% | 0% | 169.95 | 4.25 | 4.25 | 0.00 | 178.45 |
| Shampoo 180 ml | 1 | 169.00 | 5% | 0% | 160.96 | 4.02 | 4.02 | 0.00 | 169.00 |
| Sunscreen 50 g | 1 | 399.00 | 18% | 0% | 338.14 | 30.43 | 30.43 | 0.00 | 399.00 |
| Amoxicillin 500, strip of 10 | 6 | 113.10 | 5% | 0% | 64.62 | 1.62 | 1.62 | 0.00 | 67.86 |

Sum ₹814.31, round off ₹-0.31, **to pay ₹814.00**

## Bill 107: wellness and medicine, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Insulin vial | 2 | 178.45 | 5% | 5% | 322.91 | 8.07 | 8.07 | 0.00 | 339.05 |
| Shampoo 180 ml | 1 | 169.00 | 5% | 12.5% | 140.83 | 3.52 | 3.52 | 0.00 | 147.87 |
| Sunscreen 50 g | 2 | 399.00 | 18% | 5% | 642.46 | 57.82 | 57.82 | 0.00 | 758.10 |
| Amoxicillin 500, strip of 10 | 12 | 113.10 | 5% | 12.5% | 113.09 | 2.83 | 2.83 | 0.00 | 118.75 |

Sum ₹1363.77, round off ₹0.23, **to pay ₹1364.00**

## Bill 114: wellness and medicine, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹17.32.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Insulin vial | 3 | 135.96 | 5% | 10% | 359.75 | 8.99 | 8.99 | 0.00 | 377.73 |
| Shampoo 180 ml | 1 | 128.76 | 5% | 10% | 113.56 | 2.84 | 2.84 | 0.00 | 119.24 |
| Sunscreen 50 g | 1 | 270.50 | 18% | 10% | 238.58 | 21.47 | 21.47 | 0.00 | 281.52 |
| Amoxicillin 500, strip of 10 | 18 | 86.17 | 5% | 10% | 136.80 | 3.42 | 3.42 | 0.00 | 143.64 |

Sum ₹922.13, round off ₹-0.13, **to pay ₹922.00**

## Bill 121: a device, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Blood pressure monitor | 1 | 2150.00 | 5% | 0% | 2047.62 | 51.19 | 51.19 | 0.00 | 2150.00 |
| Syringe, box of 100 | 1 | 850.00 | 5% | 0% | 8.10 | 0.20 | 0.20 | 0.00 | 8.50 |

Sum ₹2158.50, round off ₹0.50, **to pay ₹2159.00**

## Bill 127: a device, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Blood pressure monitor | 1 | 2150.00 | 5% | 5% | 1945.24 | 48.63 | 48.63 | 0.00 | 2042.50 |
| Syringe, box of 100 | 3 | 850.00 | 5% | 12.5% | 21.25 | 0.53 | 0.53 | 0.00 | 22.31 |

Sum ₹2064.81, round off ₹0.19, **to pay ₹2065.00**

## Bill 134: a device, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹64.80.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Blood pressure monitor | 2 | 1638.09 | 5% | 10% | 2889.59 | 72.24 | 72.24 | 0.00 | 3034.07 |
| Syringe, box of 100 | 50 | 647.61 | 5% | 10% | 285.59 | 7.14 | 7.14 | 0.00 | 299.87 |

Sum ₹3333.94, round off ₹0.06, **to pay ₹3334.00**

## Bill 141: expensive and tax-free, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Life-saving medicine, tax-free | 1 | 2499.99 | 0% | 0% | 2499.99 | 0.00 | 0.00 | 0.00 | 2499.99 |
| Paracetamol 650, strip of 15 | 1 | 30.91 | 5% | 0% | 1.96 | 0.05 | 0.05 | 0.00 | 2.06 |

Sum ₹2502.05, round off ₹-0.05, **to pay ₹2502.00**

## Bill 147: expensive and tax-free, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Life-saving medicine, tax-free | 2 | 2499.99 | 0% | 5% | 4749.98 | 0.00 | 0.00 | 0.00 | 4749.98 |
| Paracetamol 650, strip of 15 | 15 | 30.91 | 5% | 12.5% | 25.77 | 0.64 | 0.64 | 0.00 | 27.05 |

Sum ₹4777.03, round off ₹-0.03, **to pay ₹4777.00**

## Bill 154: expensive and tax-free, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹108.45.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Life-saving medicine, tax-free | 3 | 1999.99 | 0% | 10% | 5291.97 | 0.00 | 0.00 | 0.00 | 5291.97 |
| Paracetamol 650, strip of 15 | 16 | 23.55 | 5% | 10% | 22.16 | 0.55 | 0.55 | 0.00 | 23.26 |

Sum ₹5315.23, round off ₹-0.23, **to pay ₹5315.00**

## Bill 161: small amounts, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Syringe, box of 100 | 1 | 850.00 | 5% | 0% | 8.10 | 0.20 | 0.20 | 0.00 | 8.50 |
| Nicotine gum, pack of 10 | 1 | 85.50 | 18% | 0% | 7.25 | 0.65 | 0.65 | 0.00 | 8.55 |

Sum ₹17.05, round off ₹-0.05, **to pay ₹17.00**

## Bill 167: small amounts, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Syringe, box of 100 | 2 | 850.00 | 5% | 5% | 15.39 | 0.38 | 0.38 | 0.00 | 16.15 |
| Nicotine gum, pack of 10 | 2 | 85.50 | 18% | 12.5% | 12.68 | 1.14 | 1.14 | 0.00 | 14.96 |

Sum ₹31.11, round off ₹-0.11, **to pay ₹31.00**

## Bill 174: small amounts, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹0.66.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Syringe, box of 100 | 3 | 647.61 | 5% | 10% | 17.13 | 0.43 | 0.43 | 0.00 | 17.99 |
| Nicotine gum, pack of 10 | 3 | 57.96 | 18% | 10% | 15.33 | 1.38 | 1.38 | 0.00 | 18.09 |

Sum ₹36.08, round off ₹-0.08, **to pay ₹36.00**

## Bill 181: a long bill, size 1, no discount

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 7 | 30.91 | 5% | 0% | 13.74 | 0.34 | 0.34 | 0.00 | 14.42 |
| Amoxicillin 500, strip of 10 | 3 | 113.10 | 5% | 0% | 32.31 | 0.81 | 0.81 | 0.00 | 33.93 |
| Insulin vial | 1 | 178.45 | 5% | 0% | 169.95 | 4.25 | 4.25 | 0.00 | 178.45 |
| Shampoo 180 ml | 1 | 169.00 | 5% | 0% | 160.96 | 4.02 | 4.02 | 0.00 | 169.00 |
| Sanitary pads, tax-free | 1 | 49.00 | 0% | 0% | 49.00 | 0.00 | 0.00 | 0.00 | 49.00 |
| Sunscreen 50 g | 1 | 399.00 | 18% | 0% | 338.14 | 30.43 | 30.43 | 0.00 | 399.00 |
| Nicotine gum, pack of 10 | 2 | 85.50 | 18% | 0% | 14.50 | 1.30 | 1.30 | 0.00 | 17.10 |
| Life-saving medicine, tax-free | 1 | 2499.99 | 0% | 0% | 2499.99 | 0.00 | 0.00 | 0.00 | 2499.99 |

Sum ₹3360.89, round off ₹0.11, **to pay ₹3361.00**

## Bill 187: a long bill, size 2, 5% and 12.5% on the lines in turn

Prices include GST. Discount on the whole bill: ₹0.00.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 8 | 30.91 | 5% | 5% | 14.92 | 0.37 | 0.37 | 0.00 | 15.66 |
| Amoxicillin 500, strip of 10 | 7 | 113.10 | 5% | 12.5% | 65.97 | 1.65 | 1.65 | 0.00 | 69.27 |
| Insulin vial | 1 | 178.45 | 5% | 5% | 161.45 | 4.04 | 4.04 | 0.00 | 169.53 |
| Shampoo 180 ml | 1 | 169.00 | 5% | 12.5% | 140.83 | 3.52 | 3.52 | 0.00 | 147.87 |
| Sanitary pads, tax-free | 2 | 49.00 | 0% | 5% | 93.10 | 0.00 | 0.00 | 0.00 | 93.10 |
| Sunscreen 50 g | 1 | 399.00 | 18% | 12.5% | 295.86 | 26.63 | 26.63 | 0.00 | 349.12 |
| Nicotine gum, pack of 10 | 5 | 85.50 | 18% | 5% | 34.41 | 3.10 | 3.10 | 0.00 | 40.61 |
| Life-saving medicine, tax-free | 1 | 2499.99 | 0% | 12.5% | 2187.49 | 0.00 | 0.00 | 0.00 | 2187.49 |

Sum ₹3072.65, round off ₹0.35, **to pay ₹3073.00**

## Bill 194: a long bill, size 3, sale to a business, prices without GST

Prices do not include GST. Discount on the whole bill: ₹56.41.

| product | units | price per pack | GST | line discount | taxable | CGST | SGST | IGST | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Paracetamol 650, strip of 15 | 11 | 23.55 | 5% | 10% | 15.23 | 0.38 | 0.38 | 0.00 | 15.99 |
| Amoxicillin 500, strip of 10 | 9 | 86.17 | 5% | 10% | 68.39 | 1.71 | 1.71 | 0.00 | 71.81 |
| Insulin vial | 2 | 135.96 | 5% | 10% | 239.84 | 6.00 | 6.00 | 0.00 | 251.84 |
| Shampoo 180 ml | 1 | 128.76 | 5% | 10% | 113.56 | 2.84 | 2.84 | 0.00 | 119.24 |
| Sanitary pads, tax-free | 1 | 39.20 | 0% | 10% | 34.57 | 0.00 | 0.00 | 0.00 | 34.57 |
| Sunscreen 50 g | 2 | 270.50 | 18% | 10% | 477.16 | 42.94 | 42.94 | 0.00 | 563.04 |
| Nicotine gum, pack of 10 | 10 | 57.96 | 18% | 10% | 51.12 | 4.60 | 4.60 | 0.00 | 60.32 |
| Life-saving medicine, tax-free | 1 | 1999.99 | 0% | 10% | 1763.99 | 0.00 | 0.00 | 0.00 | 1763.99 |

Sum ₹2880.80, round off ₹0.20, **to pay ₹2881.00**
