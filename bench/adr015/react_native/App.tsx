// The small home screen of ADR-015 in React Native. The same screen: ../pwa/main.jsx and ../flutter/main.dart.
import React from 'react';
import { StyleSheet, Text, View } from 'react-native';

const HOURS = [900, 2100, 3400, 4300, 3900, 2600, 1900, 2200, 3300, 4700, 5600, 4400, 2460, 1100];
const ROWS = [['Profit today', '₹8,940'], ['Expiring soon', '₹3,420'], ['Refills this week', '10']];
const MOST = Math.max(...HOURS);

export default function App() {
  return (
    <View style={styles.page}>
      <Text style={styles.text}>Sold today</Text>
      <Text style={styles.number}>₹42,860</Text>
      <Text style={[styles.text, styles.good]}>↑ ₹3,140 more than last Sunday</Text>
      <View style={styles.bars}>
        {HOURS.map((amount, hour) => (
          <View key={hour} style={[styles.bar, { height: (100 * amount) / MOST }]} />
        ))}
      </View>
      {ROWS.map(([name, value]) => (
        <View key={name} style={styles.row}>
          <Text style={styles.text}>{name}</Text>
          <Text style={styles.text}>{value}</Text>
        </View>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  page: { flex: 1, padding: 24, paddingTop: 60, backgroundColor: '#f5f6f7' },
  text: { fontSize: 18, color: '#0b0d10' },
  number: { fontSize: 64, fontWeight: '600', color: '#0b0d10' },
  good: { color: '#0a6b3a' },
  bars: { flexDirection: 'row', alignItems: 'flex-end', gap: 5, height: 100, marginVertical: 16 },
  bar: { flex: 1, borderRadius: 6, backgroundColor: '#0b0d10' },
  row: { flexDirection: 'row', justifyContent: 'space-between', paddingVertical: 12 },
});
