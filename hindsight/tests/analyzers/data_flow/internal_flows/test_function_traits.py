"""Tests for function_traits.py — language detection and coarse per-function facts."""

from hindsight.analyzers.data_flow.internal_flows.function_traits import (
    detect_language,
    dispatches_async,
    is_initializer,
    is_ui,
)
from hindsight.analyzers.data_flow.internal_flows.models import LANG_C, LANG_OBJC, LANG_OTHER, LANG_SWIFT


def test_detect_language_by_extension():
    assert detect_language("Cart.swift") == LANG_SWIFT
    assert detect_language("Cart.m") == LANG_OBJC
    assert detect_language("Cart.mm") == LANG_OBJC
    assert detect_language("Cart.h") == LANG_OBJC
    assert detect_language("cart.c") == LANG_C
    assert detect_language("cart.py") == LANG_OTHER


def test_is_initializer_objc():
    assert is_initializer("Cart::initWithItems:", LANG_OBJC) is True
    assert is_initializer("Cart::init", LANG_OBJC) is True
    assert is_initializer("Cart::addItem:", LANG_OBJC) is False


def test_is_initializer_swift():
    assert is_initializer("Cart::init(items:)", LANG_SWIFT) is True
    assert is_initializer("Cart::init", LANG_SWIFT) is True
    assert is_initializer("Cart::addItem(_:)", LANG_SWIFT) is False


def test_is_initializer_free_function_is_false():
    assert is_initializer("init", LANG_SWIFT) is False


def test_dispatches_async_detects_common_patterns():
    assert dispatches_async("dispatch_async(dispatch_get_main_queue(), ^{ });", LANG_OBJC) is True
    assert dispatches_async("DispatchQueue.main.async { self.label.text = x }", LANG_SWIFT) is True
    assert dispatches_async("Task { await self.load() }", LANG_SWIFT) is True
    assert dispatches_async("self.total += price;", LANG_OBJC) is False


def test_is_ui_detects_ui_tokens():
    assert is_ui("self.statusLabel.text = \"done\"", LANG_SWIFT) is False  # no UI token by itself
    assert is_ui("@IBOutlet weak var statusLabel: UILabel!", LANG_SWIFT) is True
    assert is_ui("UIViewController *vc = [self.navigationController topViewController];", LANG_OBJC) is True
    assert is_ui("self.total += price;", LANG_OBJC) is False
