import { Children, createElement, type PropsWithChildren } from 'react';
import type { Components, ExtraProps } from 'react-markdown';

const terms: Record<string, string> = {
  票拟: '内阁拟定的处理建议，供皇帝朱批采纳或驳回。',
  发回改票: '驳回当前方案，令内阁或原衙门重新拟办。',
  内帑: '皇帝私库（内承运库），独立于户部国库之外。',
  太仓: '户部主库（国库），统筹军饷、官俸与各省解银。',
  起解: '地方收齐银粮后正式押运上缴朝廷。',
  催科: '官府督催百姓按期缴纳赋税。',
  解银: '地方将征收的税银押运送往京师或边镇。',
  逋赋: '各省州县历年拖欠未缴的赋税。',
  司礼监: '宫中最高太监衙门，掌管代批奏章与印信。',
  东厂: '由太监统领的特务侦缉机构。',
  考成: '朝廷按期考核官员钱粮与政务实绩的制度。',
  署理: '官缺未补时，由他人暂时代理职务。',
};

const pattern = new RegExp(`(${Object.keys(terms).sort((a, b) => b.length - a.length).join('|')})`);

export function glossaryText(text: string) {
  return text.split(pattern).map((part, index) => index % 2
    ? <abbr key={index} className="ming-term" data-tip={terms[part]} aria-label={`${part}：${terms[part]}`}>{part}</abbr>
    : part);
}

// Nested Markdown elements handle their own text, so each term is marked once.
function withGlossary(tag: 'p' | 'li' | 'strong' | 'em') {
  return ({ node, children, ...props }: PropsWithChildren<ExtraProps>) => createElement(tag, props,
    Children.map(children, child => typeof child === 'string' ? glossaryText(child) : child));
}

export const glossaryComponents: Components = {
  p: withGlossary('p'),
  li: withGlossary('li'),
  strong: withGlossary('strong'),
  em: withGlossary('em'),
};
