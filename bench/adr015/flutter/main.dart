// The small home screen of ADR-015 in Flutter. The same screen: ../pwa/main.jsx and ../react_native/App.tsx.
import 'dart:math';

import 'package:flutter/material.dart';

const hours = [900, 2100, 3400, 4300, 3900, 2600, 1900, 2200, 3300, 4700, 5600, 4400, 2460, 1100];
const rows = [
  ['Profit today', '₹8,940'],
  ['Expiring soon', '₹3,420'],
  ['Refills this week', '10'],
];
const ink = Color(0xff0b0d10);
const text = TextStyle(fontSize: 18, color: ink);

void main() => runApp(const Home());

class Home extends StatelessWidget {
  const Home({super.key});

  @override
  Widget build(BuildContext context) {
    final most = hours.reduce(max);
    return MaterialApp(
      home: Scaffold(
        backgroundColor: const Color(0xfff5f6f7),
        body: SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text('Sold today', style: text),
                const Text('₹42,860', style: TextStyle(fontSize: 64, color: ink, fontWeight: FontWeight.w600)),
                const Text('↑ ₹3,140 more than last Sunday', style: TextStyle(fontSize: 18, color: Color(0xff0a6b3a))),
                const SizedBox(height: 16),
                SizedBox(
                  height: 100,
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      for (final amount in hours)
                        Expanded(
                          child: Container(
                            margin: const EdgeInsets.only(right: 5),
                            height: 100 * amount / most,
                            decoration: BoxDecoration(color: ink, borderRadius: BorderRadius.circular(6)),
                          ),
                        ),
                    ],
                  ),
                ),
                for (final row in rows)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 12),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      children: [Text(row[0], style: text), Text(row[1], style: text)],
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
